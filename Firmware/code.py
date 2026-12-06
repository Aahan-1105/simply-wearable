import time
import math
import random
import alarm
import busio
import displayio
import analogio
import digitalio
import microcontroller
import terminalio
from adafruit_display_text import label
from adafruit_displayio_ssd1306 import SSD1306

try:
    import bitmaptools
except ImportError:
    bitmaptools = None

try:
    from i2cdisplaybus import I2CDisplayBus
except ImportError:
    from displayio import I2CDisplay as I2CDisplayBus

pin = microcontroller.pin
nvm = microcontroller.nvm

TIMEOUT = 8
FLUID_TIMEOUT = 20
FRAME_TIME = 0.12
HOLD_TIME = 1.0
GOAL = 8000
LOW_V = 3.4
SAVE_EVERY = 500
BG_EVERY = 60
STRIDE = 0.75
CAL_PER_STEP = 0.04
USE_SLEEP = True
BATT_PAGE = 5
SLEEP_PAGE = True
FLUID_HOME = True
PARTICLES = 100
I2C_FREQ = 400000
TILT_SWAP = False
FLIP_X = False
FLIP_Y = False
SHAKE = 0.8
MOTION_GAIN = 1.5

# screen
displayio.release_displays()
i2c = busio.I2C(scl=pin.P0_20, sda=pin.P0_17, frequency=I2C_FREQ)
bus = I2CDisplayBus(i2c, device_address=0x3C)
display = SSD1306(bus, width=128, height=32)
display.auto_refresh = False


def screen_power(on):
    if on:
        bus.send(0xAF, b"")
    else:
        bus.send(0xAE, b"")


# imu
IMU = 0x68


def imu_write(reg, val):
    while not i2c.try_lock():
        pass
    try:
        i2c.writeto(IMU, bytes([reg, val]))
    finally:
        i2c.unlock()


def imu_read(reg, n):
    buf = bytearray(n)
    while not i2c.try_lock():
        pass
    try:
        i2c.writeto_then_readfrom(IMU, bytes([reg]), buf)
    finally:
        i2c.unlock()
    return buf


imu_ok = False
time.sleep(0.3)
for i in range(5):
    try:
        if imu_read(0x00, 1)[0] == 0xD1:
            imu_ok = True
            break
    except Exception:
        pass
    time.sleep(0.2)

if imu_ok:
    imu_write(0x7E, 0xB6)
    time.sleep(0.1)
    imu_write(0x7E, 0x11)
    time.sleep(0.1)
    imu_write(0x40, 0x28)
    imu_write(0x7A, 0x15)
    imu_write(0x7B, 0x0B)
    imu_write(0x7E, 0xB2)


def get_steps():
    b = imu_read(0x78, 2)
    return b[0] + b[1] * 256


# saved steps
today = 0
yesterday = 0
saved_today = 0
last_sensor = 0


def save_steps():
    global saved_today
    data = today.to_bytes(4, "little") + yesterday.to_bytes(4, "little") + bytes([0xA5])
    nvm[0:9] = data
    saved_today = today


if nvm[8] == 0xA5:
    today = int.from_bytes(nvm[0:4], "little")
    yesterday = int.from_bytes(nvm[4:8], "little")
    saved_today = today
else:
    save_steps()


def update_steps():
    global today, last_sensor
    if not imu_ok:
        return
    count = get_steps()
    today = today + (count - last_sensor) % 65536
    last_sensor = count
    if today - saved_today >= SAVE_EVERY:
        save_steps()


def new_day():
    global today, yesterday
    update_steps()
    yesterday = today
    today = 0
    save_steps()


# buttons
def make_button(p):
    b = digitalio.DigitalInOut(p)
    b.pull = digitalio.Pull.UP
    return b


btn1 = make_button(pin.P0_08)
btn2 = make_button(pin.P0_24)

# battery
adc = analogio.AnalogIn(pin.P0_31)


def get_battery():
    total = 0
    for i in range(16):
        total = total + adc.value
    avg = total / 16
    return avg / 65535 * adc.reference_voltage * 2


def get_percent(v):
    pct = int((v - 3.3) / (4.2 - 3.3) * 100)
    if pct < 0:
        pct = 0
    if pct > 100:
        pct = 100
    return pct


# pages
def make_label(text, y):
    lbl = label.Label(terminalio.FONT, text=text)
    lbl.anchor_point = (0.5, 0.5)
    lbl.anchored_position = (64, y)
    return lbl


home = displayio.Group()
frames = 0
cat = None

PW = 66
PH = 18
grid = bytearray(PW * PH)
pos = [0] * PARTICLES
sleepy = [0] * PARTICLES
order_fwd = list(range(PARTICLES))
order_rev = list(range(PARTICLES - 1, -1, -1))
around = [-PW - 1, -PW, -PW + 1, -1, 1, PW - 1, PW, PW + 1]
fgx = 0.0
fgy = 0.0
lowx = 0.0
lowy = 0.0
fluid_tick = 0
last_dir = (9, 9)
use_blit = bitmaptools is not None

if FLUID_HOME:
    fluid_bmp = displayio.Bitmap(PW, PH, 2)
    fluid_palette = displayio.Palette(2)
    fluid_palette[0] = 0x000000
    fluid_palette[1] = 0xFFFFFF
    fluid_group = displayio.Group(scale=2)
    fluid_group.append(displayio.TileGrid(fluid_bmp, pixel_shader=fluid_palette, x=-1, y=-1))
    home.append(fluid_group)
else:
    try:
        bmp = displayio.OnDiskBitmap("/anim.bmp")
        frames = bmp.height // 32
        anim = displayio.TileGrid(bmp, pixel_shader=bmp.pixel_shader, tile_width=128, tile_height=32)
        home.append(anim)
    except Exception:
        cat = label.Label(terminalio.FONT, text="=^.^=", scale=2)
        cat.anchor_point = (0.5, 0.5)
        cat.anchored_position = (64, 16)
        home.append(cat)


def draw_fluid():
    global use_blit
    if use_blit:
        try:
            bitmaptools.arrayblit(fluid_bmp, grid)
            return
        except Exception:
            use_blit = False
    fluid_bmp.fill(0)
    for i in range(PARTICLES):
        p = pos[i]
        fluid_bmp[p % PW, p // PW] = 1


def reset_fluid():
    for i in range(PW * PH):
        grid[i] = 0
    for x in range(PW):
        grid[x] = 1
        grid[(PH - 1) * PW + x] = 1
    for y in range(PH):
        grid[y * PW] = 1
        grid[y * PW + PW - 1] = 1
    for i in range(PARTICLES):
        x = 20 + i % 25
        y = 16 - i // 25
        pos[i] = y * PW + x
        grid[pos[i]] = 1
        sleepy[i] = 0
    draw_fluid()


def to_signed(v):
    if v >= 32768:
        v = v - 65536
    return v


def sign(v):
    if v > 0:
        return 1
    if v < 0:
        return -1
    return 0


def fluid_step():
    global fgx, fgy, lowx, lowy, fluid_tick, last_dir
    fluid_tick = fluid_tick + 1
    ux = 0
    uy = 1
    speed = 3
    shake = False
    if imu_ok:
        b = imu_read(0x12, 6)
        ax = to_signed(b[0] + b[1] * 256) / 16384
        ay = to_signed(b[2] + b[3] * 256) / 16384
        az = to_signed(b[4] + b[5] * 256) / 16384
        gx = -ax
        gy = ay
        if TILT_SWAP:
            gx, gy = gy, gx
        if FLIP_X:
            gx = -gx
        if FLIP_Y:
            gy = -gy
        if fluid_tick == 1:
            lowx = gx
            lowy = gy
        lowx = lowx * 0.9 + gx * 0.1
        lowy = lowy * 0.9 + gy * 0.1
        ex = lowx + (gx - lowx) * MOTION_GAIN
        ey = lowy + (gy - lowy) * MOTION_GAIN
        fgx = fgx * 0.4 + ex * 0.6
        fgy = fgy * 0.4 + ey * 0.6
        if abs(math.sqrt(ax * ax + ay * ay + az * az) - 1) > SHAKE:
            shake = True
        ux = 0
        uy = 0
        mag = max(abs(fgx), abs(fgy))
        if mag > 0.15:
            speed = 1 + int(mag * 3)
            if speed > 4:
                speed = 4
            if abs(fgx) > 2 * abs(fgy):
                ux = sign(fgx)
            elif abs(fgy) > 2 * abs(fgx):
                uy = sign(fgy)
            else:
                ux = sign(fgx)
                uy = sign(fgy)

    if (ux, uy) != last_dir or shake:
        last_dir = (ux, uy)
        for i in range(PARTICLES):
            sleepy[i] = 0

    if ux == 0 and uy == 0 and not shake:
        return

    if ux == 0:
        m = uy * PW
        offs_a = [m, m - 1, m + 1, -1, 1]
        offs_b = [m, m + 1, m - 1, 1, -1]
    elif uy == 0:
        m = ux
        offs_a = [m, m - PW, m + PW, -PW, PW]
        offs_b = [m, m + PW, m - PW, PW, -PW]
    else:
        m = ux + uy * PW
        offs_a = [m, ux, uy * PW, ux - uy * PW, -ux + uy * PW]
        offs_b = [m, uy * PW, ux, -ux + uy * PW, ux - uy * PW]

    if fluid_tick & 1:
        order = order_fwd
    else:
        order = order_rev

    changed = False
    for i in order:
        if sleepy[i] > 0:
            sleepy[i] = sleepy[i] - 1
            continue
        p = pos[i]
        if shake:
            offs = [around[random.randrange(8)]]
        elif (i + fluid_tick) & 1:
            offs = offs_a
        else:
            offs = offs_b
        moved = False
        for k in range(len(offs)):
            o = offs[k]
            if grid[p + o] != 0:
                continue
            grid[p] = 0
            p = p + o
            if k == 0:
                steps = speed
            elif k >= 3:
                steps = 3
            else:
                steps = 1
            while steps > 1 and grid[p + o] == 0:
                p = p + o
                steps = steps - 1
            grid[p] = 1
            pos[i] = p
            moved = True
            break
        if moved:
            changed = True
        else:
            sleepy[i] = 4

    if changed:
        draw_fluid()


if FLUID_HOME:
    reset_fluid()

steps_page = displayio.Group()
steps_l1 = make_label("Steps", 9)
steps_l2 = make_label("", 24)
steps_page.append(steps_l1)
steps_page.append(steps_l2)

compare_page = displayio.Group()
compare_l1 = make_label("", 9)
compare_l2 = make_label("", 24)
compare_page.append(compare_l1)
compare_page.append(compare_l2)

dist_page = displayio.Group()
dist_l1 = make_label("", 9)
dist_l2 = make_label("", 24)
dist_page.append(dist_l1)
dist_page.append(dist_l2)

sw_page = displayio.Group()
sw_l1 = make_label("Stopwatch", 9)
sw_l2 = make_label("00:00.0", 24)
sw_page.append(sw_l1)
sw_page.append(sw_l2)

batt_page = displayio.Group()
batt_l1 = make_label("Battery", 9)
batt_l2 = make_label("", 24)
batt_page.append(batt_l1)
batt_page.append(batt_l2)

credits_page = displayio.Group()
credits_page.append(make_label("simply_wearable", 9))
credits_page.append(make_label("made by Aahan", 24))

sleep_page = displayio.Group()
sleep_l1 = make_label("Sleep test", 9)
sleep_l2 = make_label("", 24)
sleep_page.append(sleep_l1)
sleep_page.append(sleep_l2)

pages = [home, steps_page, compare_page, dist_page, sw_page, batt_page, credits_page]
if SLEEP_PAGE:
    pages.append(sleep_page)
root = displayio.Group()
for p in pages:
    root.append(p)
display.root_group = root

shifts = [(0, 0), (2, 0), (2, -1), (0, -1), (-2, -1), (-2, 0)]
shift_index = 0


def show_page(n):
    for i in range(len(pages)):
        pages[i].hidden = (i != n)


# stopwatch
sw_running = False
sw_start = 0
sw_elapsed = 0


def sw_time(now):
    if sw_running:
        return sw_elapsed + now - sw_start
    return sw_elapsed


# state
boot_time = time.monotonic()
sleep_count = 0
sleep_errors = 0
last_sleep = 0
total_sleep = 0
screen_on = False
page = 0
frame = 0
last_press = 0
last_anim = 0
last_update = 0
last_bg = 0
msg_until = 0
wake_time = 0
p1_was = True
p2_was = True
p2_down = 0
p2_fired = True
ignore2 = False


def update_page(now):
    global last_anim, last_update, frame
    if page == 0:
        if FLUID_HOME:
            fluid_step()
        elif frames > 0 and now - last_anim > FRAME_TIME:
            last_anim = now
            frame = frame + 1
            anim[0] = frame % frames
        elif cat is not None and now - last_anim > 0.6:
            last_anim = now
            frame = frame + 1
            if frame % 6 == 0:
                cat.text = "=-.-="
            else:
                cat.text = "=^.^="
        return

    rate = 0.5
    if page == 4:
        rate = 0.1
    if page == 5:
        rate = 1
    if now - last_update < rate:
        return
    last_update = now

    if page == 1:
        update_steps()
        if not imu_ok:
            steps_l1.text = "IMU not found"
            steps_l2.text = ""
        else:
            steps_l1.text = "Steps " + str(today) + "/" + str(GOAL)
            if now < msg_until:
                steps_l2.text = "New day!"
            elif today >= GOAL:
                steps_l2.text = "GOAL REACHED!"
            else:
                pct = today * 100 // GOAL
                filled = pct // 10
                steps_l2.text = "[" + "#" * filled + "-" * (10 - filled) + "] " + str(pct) + "%"
    elif page == 2:
        update_steps()
        compare_l1.text = "Today: " + str(today)
        compare_l2.text = "Yesterday: " + str(yesterday)
    elif page == 3:
        update_steps()
        km = today * STRIDE / 1000
        cal = int(today * CAL_PER_STEP)
        dist_l1.text = "Dist: {:.2f} km".format(km)
        dist_l2.text = "Cal: " + str(cal) + " kcal"
    elif page == 4:
        t = sw_time(now)
        mins = int(t // 60)
        secs = t - mins * 60
        if sw_running:
            sw_l1.text = "Stopwatch RUN"
        else:
            sw_l1.text = "Stopwatch STOP"
        sw_l2.text = "{:02d}:{:04.1f}".format(mins, secs)
    elif page == 7:
        up = time.monotonic() - boot_time
        pct = 0
        if up > 0:
            pct = int(total_sleep * 100 / up)
        sleep_l1.text = "Slept " + str(sleep_count) + "x  err " + str(sleep_errors)
        sleep_l2.text = "asleep " + str(pct) + "% last " + str(int(last_sleep)) + "s"
    elif page == 5:
        v = get_battery()
        batt_l1.text = "Battery: {:.2f}V".format(v)
        if v < LOW_V:
            batt_l2.text = str(get_percent(v)) + "%  LOW!"
        else:
            batt_l2.text = str(get_percent(v)) + "%"


def wake_screen(now):
    global screen_on, page, last_press, last_update, shift_index, wake_time
    shift_index = (shift_index + 1) % len(shifts)
    for i in range(1, len(pages)):
        pages[i].x = shifts[shift_index][0]
        pages[i].y = shifts[shift_index][1]
    page = 0
    if get_battery() < LOW_V:
        page = BATT_PAGE
    show_page(page)
    last_update = 0
    update_page(now)
    display.refresh()
    screen_power(True)
    screen_on = True
    last_press = now
    wake_time = now


def go_to_sleep(now):
    global btn1, btn2, sleep_count, sleep_errors, last_sleep, total_sleep
    btn1.deinit()
    btn2.deinit()
    try:
        alarms = [
            alarm.pin.PinAlarm(pin=pin.P0_08, value=False, pull=True),
            alarm.pin.PinAlarm(pin=pin.P0_24, value=False, pull=True),
        ]
        wake_at = last_bg + BG_EVERY
        if wake_at < now + 1:
            wake_at = now + 1
        alarms.append(alarm.time.TimeAlarm(monotonic_time=wake_at))
        print("sleeping")
        t0 = time.monotonic()
        alarm.light_sleep_until_alarms(*alarms)
        last_sleep = time.monotonic() - t0
        total_sleep = total_sleep + last_sleep
        sleep_count = sleep_count + 1
        print("woke up after", last_sleep)
    except Exception as e:
        print("sleep problem:", e)
        sleep_errors = sleep_errors + 1
        time.sleep(0.05)
    btn1 = make_button(pin.P0_08)
    btn2 = make_button(pin.P0_24)


screen_power(False)
last_bg = time.monotonic()

while True:
    now = time.monotonic()

    if not screen_on:
        if USE_SLEEP:
            go_to_sleep(now)
        else:
            time.sleep(0.02)
        now = time.monotonic()
        p1_was = True
        p2_was = True

    p1_now = btn1.value
    p2_now = btn2.value
    down1 = p1_was and not p1_now
    down2 = p2_was and not p2_now
    up2 = (not p2_was) and p2_now
    p1_was = p1_now
    p2_was = p2_now

    short2 = False
    long2 = False
    if down2:
        p2_down = now
        p2_fired = False
    if (not p2_now) and (not down2) and (not p2_fired) and (not ignore2):
        if now - p2_down > HOLD_TIME:
            long2 = True
            p2_fired = True
    if up2:
        if (not p2_fired) and (not ignore2):
            short2 = True
        ignore2 = False

    if down1 or down2:
        if not screen_on:
            wake_screen(now)
            if down2:
                ignore2 = True
        elif down1 and now - wake_time > 0.2:
            page = page + 1
            if page >= len(pages):
                page = 0
            show_page(page)
            last_update = 0
        last_press = now

    if (not p1_now) or (not p2_now):
        last_press = now

    if screen_on:
        if short2 and page == 0:
            update_steps()
            screen_power(False)
            screen_on = False
        if short2 and page == 4:
            if sw_running:
                sw_elapsed = sw_elapsed + now - sw_start
                sw_running = False
            else:
                sw_start = now
                sw_running = True
        if long2 and page == 4:
            sw_running = False
            sw_elapsed = 0
            last_update = 0
        if long2 and page == 1 and imu_ok:
            new_day()
            msg_until = now + 1.5
            last_update = 0

    if now - last_bg >= BG_EVERY:
        update_steps()
        last_bg = now

    if screen_on:
        limit = TIMEOUT
        if page == 0 and FLUID_HOME:
            limit = FLUID_TIMEOUT
        if now - last_press > limit:
            update_steps()
            screen_power(False)
            screen_on = False
        else:
            update_page(now)
            display.refresh()
            if not (FLUID_HOME and page == 0):
                time.sleep(0.02)
