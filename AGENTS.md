# AGENTS.md

Context for AI coding assistants working in this repository: commands, conventions, troubleshooting,
design decisions and lessons learned. People should start with the [readme](readme.md) and
[`docs/`](docs/).

## Project

C++17 drivers and a small command-line application (`logic::Logic`) for the Arduino Nano ESP32
(ESP32-S3). The same application runs on **ESP-IDF 6.0** and **Zephyr RTOS 4.4.2**: each platform has its
own factory (`factory::Esp32s3`, `factory::Zephyr`, plus `factory::Stub` for tests) and its own driver
implementations next to the interfaces in `main/`. See [docs/architecture.md](docs/architecture.md).

## Glossary

| Term | Meaning |
|---|---|
| P02 | The application: the entry point (`main/source/main.cpp` on ESP-IDF, `zephyr/app/src/main.cpp` on Zephyr) creates the platform's factory and runs `logic::Logic`. Board definitions, MCUboot and Zephyr's samples are not P02 |
| Board | The hardware (e.g. Arduino Nano ESP32, Daisy Seed): chip, memory, pins, LEDs, buttons |
| Board definition | Zephyr's description of a board (`zephyr/boards/<vendor>/<board>/`): devicetree, Kconfig, flash runner, and on the Daisy MCUboot. Used by any Zephyr app on the board, not only P02, so it is documented with the board |
| Board document | One per board, in the board definition directory (`zephyr/boards/<vendor>/<board>/doc/index.md`, like Zephyr's own boards, so it is copied with the board): the board and its board definition. Can be copied into another project without removing anything – nothing about P02, and nothing outside the board definition and Zephyr: no repository scripts, no `$P02_ROOT`, no links to other docs. It says *what* the board needs (toolchain, modules, udev rules, `<board root>` in commands); the P02 board document says how this repository provides it. Design decisions about the board definition are summarised in it (one line each); the full table, lessons and verification notes are in the board definition's own `AGENTS.md`, which is copied with it |
| P02 board document | One per board, `docs/p02_<board>.md`: what is true only for P02 on that board (wiring, app overlay, P02's memory use; building and flashing P02 only where it differs from the platform guides – the Nano's is in `platform_esp_idf.md` and `platform_zephyr.md`, the Daisy's and the Nucleo-G0B1RE's in their P02 board documents). Decisions about P02 on a board stay in AGENTS.md |
| Board target | The full name given to `west build -b`: `arduino_nano_esp32/esp32s3/procpu`, `daisy_seed`, `daisy_seed/stm32h750xx/ram_load`, `nucleo_g0b1re`. One board definition can have several. Zephyr completes a short name with the SoC: `-b daisy_seed` gives `CONFIG_BOARD_TARGET="daisy_seed/stm32h750xx"` |
| Platform | What P02 runs on: ESP-IDF or Zephyr, each with its own factory. Not the *environment*, which is the shell setup for one platform (`export.sh`, `tools/zephyr_env.sh`) |
| App overlay | `zephyr/app/boards/<board target, / → _>.overlay`: P02's wiring on one board target (`p02-led`, `zephyr,user`). Not part of the board definition |
| `docs/boards.md` | What is true for P02 on every board: what a board needs, the supported boards |
| Firmware update | Installing a new P02 version through MCUboot's two slots (`slot0_partition`, `slot1_partition`), in the swap or the RAM-load variant. Zephyr only: no firmware updates on ESP-IDF. Not *flashing* or a *recovery upload*, which only put bytes into a slot |
| fuz (firmware update module) | Firmware Update for Zephyr: the Zephyr module that will carry out firmware updates, receiving a new image over SMP and letting MCUboot test, confirm or revert it. In its own repository, as a submodule in `modules/fuz`, enabled with `CONFIG_FUZ`. It knows nothing of P02. Not *firmware update*, which is the whole process |
| Swap variant | Firmware update where P02 fits in the internal flash: it runs from slot 0 in place, and MCUboot (swap using offset) swaps the new image in from slot 1, where it is written one sector in, and starts it as a test; P02 confirms it, or the next reset reverts it. Nano, Nucleo |
| RAM-load variant | Firmware update where P02 does not fit in the internal flash: the slots are in external flash (QSPI), and MCUboot (RAM load) copies the image into RAM and runs it there. Daisy |
| Self-test behaviour | P02's stored setting for what happens when a firmware update starts a new image as a test: `pass` (P02 confirms it), `fail` (P02 reverts it), `skip` (P02 decides nothing: someone confirms or reverts by hand, and the next reset reverts). Set with `selftest pass\|fail\|skip`, kept after a reset with `store`; missing or unknown gives `skip`. Not *confirm* or *revert*, which are the decision itself. Acted on by the simulated self-test (see *Self-test after an update*) |
| Confirm mode | Who may confirm a new image while it runs as a test: fuz's `FUZ_CONFIRM` choice (`AT_BOOT`, `BY_PRODUCT` – P02's default –, `BY_CLIENT`, `BY_ANY`), built into each image. The running image's mode decides what a client's SMP image state writes are allowed to do |
| Demo build | One P02 build for one board target with a chosen version, confirm mode and signature (`none`, `demo_key`, `other_key`; and fuz's time limit for confirming, 20 s in all of them so far), in its own build directory (`zephyr/app/build/<board>_v<version>_<mode>[_<signature>]`), for showing firmware updates. Not a *variant* (swap or RAM load), which is how MCUboot runs an update |
| Flashing | Writing MCUboot and P02 with the board's runner (`west flash`: OpenOCD, esptool, `dfu-util`). No test, no revert |
| Recovery upload | `smpmgr` writing slot 0 while MCUboot is in serial recovery (the Daisy after RESET). No test, no revert |
| Signed image | An image with a signature from our private key, checked by MCUboot before it starts the image. Not *secure boot* on its own |
| Secure boot | Signed images **and** a bootloader that cannot be replaced (the chip's write and read-out protection), so only our images can run. Encrypted images (keeping the firmware secret) are a separate goal |

## Commands

All commands run from the repository root. Never mix the ESP-IDF and Zephyr environments in one shell.

```bash
# ESP-IDF (ESP-IDF 6.0 in ~/esp/esp-idf)
. ~/esp/esp-idf/export.sh
idf.py set-target esp32s3            # first time only
idf.py build
idf.py -p /dev/tty_arduino_nano_esp32 flash monitor

# Zephyr
tools/zephyr_setup.sh                # first time only
source tools/zephyr_env.sh
west build -p always --sysbuild -b arduino_nano_esp32/esp32s3/procpu -s zephyr/app -d zephyr/app/build/arduino_nano_esp32 -- -DBOARD_ROOT=$P02_ROOT/zephyr
west flash -d zephyr/app/build/arduino_nano_esp32 --esp-device /dev/tty_arduino_nano_esp32 && tio /dev/tty_arduino_nano_esp32

# Unit tests on the host (GoogleTest). Building also runs them (custom target "run" in
# tests/CMakeLists.txt); no CTest. Compiled with -Wall -Werror, so a warning fails the build.
cmake -S tests -B tests/build && cmake --build tests/build

# Tests of the Python build tools (tools/test_*.py, unittest, standard library only; CI job unit-tests)
python3 -m unittest discover -s tools -p "test_*.py"
python3 -m unittest discover -s tools/fw_update_demo -p "test_*.py"   # the firmware update demo app's

# Firmware update demo app (see Firmware update demo app below)
tools/fw_update_demo/build_demo.sh all       # the demo builds in tools/fw_update_demo/demo_builds.conf
tools/fw_update_demo/run.sh                  # the app, with the boards' CI runners paused

# Formatting (pinned clang-format) – run before committing
tools/clang-format/fix.sh
tools/clang-format/check.sh
```

## Conventions

* Each driver: headers in `main/include/driver/<name>/` (`interface.h`, `esp32s3.h`, `zephyr.h`, `stub.h`),
  sources in `main/source/driver/<name>/` (`esp32s3.cpp`, `zephyr.cpp`). `communication/` and `ml/` use the
  same interface pattern. Each build system lists its own sources (`main/CMakeLists.txt`,
  `zephyr/app/CMakeLists.txt`, `tests/CMakeLists.txt`).
* Adding a driver: interface, ESP-IDF and Zephyr implementations, stub, a `create...()` method in
  `factory::Interface` and all three factories, the `.cpp` files in the build files above, and a test. See
  [docs/architecture.md](docs/architecture.md#writing-a-driver).
* Classes are `final` where possible, member functions `noexcept`, overrides marked `override`, copy and
  move deleted for drivers; members are prefixed `my` (`myState`, `myValid`).
* Hardware is requested from the factory by role (`GpioId`, `AdcId`), never by pin number.
* Line endings: text for the serial driver's `print()` ends lines with `\r\n` – the drivers send bytes as
  they are, on both platforms (raw bytes also suit binary protocols such as mcumgr). `printf`/`printk` keep
  `\n`: ESP-IDF's stdout (`CONFIG_LIBC_STDOUT_LINE_ENDING_CRLF`) and Zephyr's console add the `\r`
  themselves, so `\r\n` there gives `\r\r\n`.
* Workflow: one feature per branch and PR, review, merge with a merge commit (see
  [docs/contributing.md](docs/contributing.md)).
* `docs/`, `readme.md` and board documents are for people: what to do and a short why. Mechanism,
  decisions, lessons and exact error bytes go in an `AGENTS.md` (the root one, or the board definition's
  own). Records for the report – verification, measurements, iterations, background and requirements – go
  in [`report/material.md`](report/material.md): records only grow, and `AGENTS.md` is loaded in every
  session.
* Decision tables (*Decision | Choice | Why*): the Why ends with `Rejected: <option> (<reason>).` and
  `Verified: <what>, <board>.` where they apply, so alternatives and evidence can be found (also with
  `grep`). Numbers in a decision are rounded and point to the measurement (`~48 KB, see Measurements`);
  the full record of a test or a measurement is a row in `report/material.md`. A board definition's own
  `AGENTS.md` keeps its records itself, since it is copied with the board: its numbers and tests stay in
  the row.
* Code comments say what the code does, plus a one-line why where a reader might otherwise "fix" it.
  Rejected options, evidence ("tested on the board") and history go only in an `AGENTS.md` or
  `report/material.md`; the comment points to the row by name, e.g. `(see AGENTS.md: Flashing)`.
* `.gitignore` ignores files without an extension; `Kconfig` and `*_defconfig` are excepted, `sdkconfig`
  is not committed.

## Do not touch

* Do not edit generated or fetched files: `deps/`, `.west/`, `.venv/`, `managed_components/`, `build/`,
  `zephyr/*/build/`, `tests/googletest/` (submodule).
* Do not edit `modules/fuz/`: it is the firmware update module's own repository (a submodule).
  Change it there, in a pull request of its own, then move the submodule here to the new commit
  on the module's `main`: `git -C modules/fuz fetch`, `git -C modules/fuz checkout <commit>`,
  `git add modules/fuz`. In `main`, the submodule only points to commits on the module's `main`:
  a pull request that moves it waits until the module's pull request is merged. While a change
  spans both repositories, a branch may point to a commit on a module branch, so that CI builds
  and tests the whole chain: open its pull request as a draft. `tools/check_fuz_submodule.sh`
  only warns on a push (`ci.yml`), and fails in a pull request to `main` that is not a draft
  (`submodule-check.yml`) until the submodule is on the module's `main`.
* Never commit `main/include/communication/wifi/esp32s3_local_config.h` (Wi-Fi credentials) or `sdkconfig`.

---

## Troubleshooting

### Setup (WSL, USB, serial)

| Error | Cause / fix |
|---|---|
| `Could not open COM3` | Windows port name used in WSL. Use `/dev/tty_arduino_nano_esp32` (see [fixed port names](docs/setup.md#fixed-port-names)). |
| `Path '/dev/ttyACM0' is not readable` | The user is not in the `dialout` group. See [Setup step 2](docs/setup.md#2-packages-in-ubuntu), then run `wsl --shutdown` in PowerShell. |
| `usbipd: error: Device is not shared` | Run `usbipd bind --busid <id>` as administrator first. |
| No `/dev/ttyACM*` in WSL | Check that `usbipd attach` is running and that the board is not in Arduino mode (`2341:0070`). |
| `/dev/ttyACM*` exists, but not `/dev/tty_arduino_nano_esp32` / `/dev/tty_daisy_seed` | The udev rules are not installed: see [fixed port names](docs/setup.md#fixed-port-names). On the Daisy, also software built before the USB product name `Daisy Seed`: flash MCUboot and P02 again. |
| `smpmgr`, `esptool` or `tio`: port busy / `multiple access on port` | Another program has the port open, often `tio` in another terminal. Quit it (`Ctrl+T`, `q`); `fuser -v /dev/ttyACM*` shows who. |
| `SerialException: device reports readiness to read but returned no data` | The board disconnected from USB (reset/re-attach). Start the monitor again. |
| `idf.py monitor` cannot open the port right after flashing | usbipd had not re-attached the board yet when the monitor started. Wait a moment and run `idf.py -p /dev/tty_arduino_nano_esp32 monitor`. (`tio` waits by itself.) |
| `tools/fw_update_demo/run.sh` does not end after the app's window is closed, and the boards' runners stay offline | A thread of the app is stuck in the kernel on a board's port (`ps -o stat,wchan` shows `D` and `usb_kill_urb` or `tty_lock`): usbipd's link to that board hangs, and such a thread cannot be killed, so `runner_pause.sh` waits for it and never resumes the runners. Unplugging the board does not reach WSL then. Detach it on the WSL side: find its vhci port in `/sys/devices/platform/vhci_hcd.0/status` (column `local_busid`, e.g. `1-3`; `/sys/bus/usb/devices/<busid>/idVendor` names the board – not the `dev` column) and run `echo <port> \| sudo tee /sys/devices/platform/vhci_hcd.0/detach`. If the app still hangs, `wsl --shutdown`. A runner that then says `A session for this runner already exists` connects by itself within a few minutes. Seen with the Nano, QR-PF2KTLE6; the app had left ~200 copies of the port open (fixed: a failed connect closes the port). |
| `tools/...sh: Permission denied`, or `git status` shows a script as modified with no changes (`git diff --summary`: `mode change 100755 => 100644`) | The file lost its executable bit (e.g. edited from Windows). `chmod +x <file>`. |

### ESP-IDF

| Error | Cause / fix |
|---|---|
| `ESP-IDF Python virtual environment ... not found` | `install.sh` has not completed. Run `cd ~/esp/esp-idf && ./install.sh esp32s3`. |
| `libusb-1.0.so.0: cannot open shared object file` (during install) | `sudo apt install -y libusb-1.0-0`, then run `install.sh` again. |
| `Current directory '.../esp-idf' is not buildable` | You are in the ESP-IDF directory. `cd` to the repository root. Remove `~/esp/esp-idf/build`. |
| CMake uses `Unix Makefiles` instead of Ninja | `ninja-build` is missing: `sudo apt install -y ninja-build`. |
| `esp32s3_local_config.h: No such file or directory` | Copy the Wi-Fi template, see [Create the Wi-Fi config](docs/platform_esp_idf.md#3-create-the-wi-fi-config-once). |
| `task_wdt: Task watchdog got triggered ... IDLE0` | A task never blocks, so the idle task cannot run. See *Sleeps shorter than one tick* under ESP-IDF pitfalls. |
| `task_wdt: Task watchdog got triggered ... - main (CPU 0)` | `Logic`'s loop stopped kicking the watchdog for 3 s: the `hang` command (expected), or something in the loop blocks. |

### Zephyr

| Error | Cause / fix |
|---|---|
| `error: the Zephyr workspace is not set up` | Run `tools/zephyr_setup.sh` first (once per clone). |
| `west: unknown command "build"` | `ZEPHYR_BASE` is not set. Run `source tools/zephyr_env.sh`. |
| `No board named 'arduino_nano_esp32' found` | Zephyr cannot find our board. Our apps: `list(APPEND BOARD_ROOT ...)` must come before `find_package(Zephyr)` in `CMakeLists.txt`. Zephyr's samples, and any build with `--sysbuild` (every P02 build, since P02 boots through MCUboot): add `-- -DBOARD_ROOT=$P02_ROOT/zephyr` – sysbuild looks up the board before the app's `CMakeLists.txt` runs. Not for the Nucleo, which is in Zephyr. |
| `devicetree error: ... 'pinctrl-names' is marked as required` (after enabling `i2c0`/`spi2`) | Disabled nodes are not checked against their bindings – errors only show when a node is enabled. Test the board with each bus enabled. |
| `CMake was unable to find a build program corresponding to "Ninja"` | `pip install ninja` in the Zephyr venv, or `sudo apt install ninja-build`. |
| `west blobs fetch` fails with `504 Gateway Time-out` | Temporary GitHub error. Run `west blobs fetch hal_espressif` again. |
| Flashing works but the monitor shows nothing | Boot output was printed before the monitor connected (usbipd re-attached the board slowly). Increase `CONFIG_BOOT_DELAY` in the app's `prj.conf`, e.g. to `3000`. |
| Strange compiler errors when building for the ESP32-S3 | The course's `env.sh` is active in the terminal. Open a new terminal and run `source tools/zephyr_env.sh`. |
| Nano: the monitor does not show `MCUboot 2nd stage bootloader` after `west flash` or RESET | Expected: after `west flash`, MCUboot prints before the monitor has opened the port; RESET disconnects USB, and the whole boot output is printed before usbipd has attached the board again. If P02 starts, MCUboot started it. A watchdog restart (`hang`) with the monitor open shows MCUboot's output. |
| `region 'FLASH' overflowed` when building P02 with `--sysbuild` | P02 no longer fits in `slot0_partition` (198 KB on the Nucleo). Check what takes the space before changing partitions: `ninja -C zephyr/app/build/<board>/app rom_report` (with sysbuild, `rom_report` is in the app's own build directory). |
| `error: P02 does not fit: header + code + TLVs … B, but <where> allows … B` (building with `--sysbuild`) | `tools/check_image_size.py`: P02's signed image is too large for the slot (or RAM) named. As for `region 'FLASH' overflowed`, check what takes the space before changing partitions. On the Nano this is the only build check: its linker does not check the slot. |
| `error: P02 does not fit in MCUboot's RAM: code, data and stacks … B, but the RAM is … B` (RAM load, building with `--sysbuild`) | `tools/check_image_size.py`: P02's code, data and stacks (the app ELF's sections) need more than MCUboot's RAM for the image (`CONFIG_BOOT_IMAGE_EXECUTABLE_RAM_SIZE` in the board's `mcuboot.conf`). Check what takes the RAM (`ninja -C zephyr/app/build/<board>/app ram_report`), or whether MCUboot's RAM and the app's `zephyr,sram` still agree. |
| `warning: MCUBOOT_UPDATE_FOOTER_SIZE ... was assigned the value '0x30' but got the value ''` (building with `--sysbuild`) | Harmless. MCUboot's sysbuild code always passes the footer size to the app, but only image management (`IMG_MANAGER`) uses it. fuz turns it on, so only the Daisy shows the warning, where fuz is off (RAM load). |
| `west flash`: `libusb_open() failed with LIBUSB_ERROR_ACCESS` (OpenOCD, Nucleo) | The ST-Link's USB device belongs to root: install `tools/udev/99-p02.rules` again (it gives `dialout` access to `0483:374b`). |
| After `west flash`, P02 is an older version than the one built (`status`, or slot 0's image size read with OpenOCD) | MCUboot's trailer from the update demo is still at the end of slot 0: `west flash` erases only the sectors it writes, and MCUboot acted on the old trailer (magic, `copy_done`, `swap_size`) and put an old v1 back in slot 0. Erase the slots (`docs/platform_zephyr.md`, update demo, step 7) and flash again. Seen on the Nucleo; the Nano (esptool also erases only what it writes) not checked. |
| `/dev/tty_nucleo_g0b1re` or `/dev/tty_arduino_nano_esp32` cannot be opened by a user in `dialout` (e.g. `ghrunner`: esptool's `Permission denied`), but by you | The port's group is `plugdev`: Ubuntu's `openocd` package (`60-openocd.rules`) sets it on everything on an ST-Link and on the ESP32-S3's USB-Serial/JTAG (`303a:1001`), the serial port included. Install `tools/udev/99-p02.rules` again, which sets `dialout` on both ports. |
| A hardware job fails with `SerialException: device reports readiness to read but returned no data`, and the board is still attached | Another program has the port open, often your own `tio`. The job's check (`fuser`) does not see it: `ghrunner` cannot see other users' processes. Quit it (`Ctrl+T`, `q`) and run the job again. To use the port while the runner is online, open `tio` with `tools/hil/runner_tio.sh <board>`, which pauses the runner. |
| `modules/fuz is empty: run 'git submodule update --init modules/fuz'` | The firmware update module (a submodule) was not fetched, e.g. a clone without `--recursive`. Run the command, or `tools/zephyr_setup.sh`, which fetches it if it is empty. |
| `CMake Warning … P02: no signing key (signing-key.pem at the repository root): building unsigned images` | `signing-key.pem` is missing at the repository root, so P02 and MCUboot are built unsigned. Fine for a board you flash with both; a board whose MCUboot came from a signed build will not start the image. Ask a maintainer for the key, put it at the repository root, and build with `-p always`. |
| `CMake Error: Not a file: .../cmake/pristine.cmake` | The build directory was made with another Zephyr installation. Delete it once: `rm -rf zephyr/app/build`. |

---

## ESP-IDF: design decisions and lessons learned

### Design decisions

| Decision | Choice | Why |
|---|---|---|
| ADC attenuation | Chosen from `referenceVoltage` in the constructor | The caller says which voltage range it needs; the driver picks the attenuation |
| ADC noise | Average of `AdcSamples` (5) reads in `readValue()`; `readVoltage()` uses it | Single reads are noisy. `adc::Zephyr` does the same |
| NVS initialisation | `nvs_flash_init()` in the NVS driver's constructor (erase and retry if the partition is full or from a newer version) | The driver works without the Wi-Fi driver having initialised flash first |
| Pins | Arduino names (`D6`, `A6`) mapped to GPIO numbers in `driver/pin/esp32s3.h`; `PhysicalPinManager` stops two drivers from claiming the same pin | Code and wiring use the names printed on the board |
| Watchdog | The task watchdog (TWDT): `esp_task_wdt_reconfigure()` (ESP-IDF has usually started it; `esp_task_wdt_init()` if not) with `trigger_panic = true` and both idle tasks still watched; the task that creates the driver is added with `esp_task_wdt_add(nullptr)` | `trigger_panic` restarts instead of only logging. The TWDT watches tasks, which fits `Logic`'s loop. Rejected: the interrupt and RTC watchdogs (for lower-level hangs). |
| Board in `status` | Hard-coded in `factory::Esp32s3`: board `arduino_nano_esp32`, board target `arduino_nano_esp32/esp32s3/procpu` (Zephyr's name for the same board) | ESP-IDF knows only the chip (`CONFIG_IDF_TARGET`), not the board; the factory already maps the Nano's pins, so it is the Nano |
| Testing the watchdog | The `hang` command, which sets a flag (`myHung`) that stops the kicks; an invalid `period` is only rejected | A user error is not a reason to restart. With a flag, the rest of the program keeps running until the restart, so `hang` can be tested on the host. Rejected: an endless loop in `handleHang()` (cannot be tested on the host). |

### Pitfalls and lessons learned

* **Sleeps shorter than one tick.** FreeRTOS ticks every 10 ms (`CONFIG_FREERTOS_HZ=100`). A shorter
  sleep busy-waits in ESP-IDF, so the task never blocks, the idle task cannot run, and the task watchdog
  fires. `Logic` therefore sleeps 10 ms.
* **`sleep()` takes seconds**, not milliseconds – use `std::this_thread::sleep_for(std::chrono::milliseconds(...))`.
* **ADC2 (A4–A7) cannot be used while Wi-Fi is active.** Use A0–A3 (ADC1) for analog sensors if Wi-Fi is
  needed.
* The Nano ESP32 ships with the Arduino bootloader – the first flash needs B1 to GND (see
  [the board document](zephyr/boards/arduino/nano_esp32/doc/index.md#first-flash-leave-arduino-mode)).

---

## Zephyr: design decisions and lessons learned

### Design decisions

| Decision | Choice | Why |
|---|---|---|
| How Zephyr gets into the project | `west.yml` in this repository, which is the west workspace (T2); Zephyr and `hal_espressif` in `deps/` | Zephyr is ~80 repositories that west fetches. The version is pinned in git, setup is one script, and CI builds the port. Rejected: git submodules (cannot follow Zephyr's own manifest). |
| Where the Zephyr drivers live | Next to the ESP32 ones in `main/` (`driver/<name>/zephyr.h/.cpp`) | Each driver's interface, ESP32, stub and Zephyr versions stay together; each build system lists its own files |
| Board | Own out-of-tree board definition, found through `BOARD_ROOT` | The Nano ESP32 is not in Zephyr; app overlays can use Arduino pin names (`arduino_nano_header`) |
| Where pins come from | Devicetree: drivers take a `gpio_dt_spec` / `adc_dt_spec` | Pin **and** polarity/gain come from the board's overlay in `zephyr/app/boards/`; no GPIO numbers in Zephyr code |
| How the factory maps hardware | Roles (`GpioId::StatusLed`, `AdcId::TempSensor`) instead of pin numbers | Each factory decides what a role means: `factory::Esp32s3` a pin, `factory::Zephyr` a devicetree node |
| ADC attenuation | `zephyr,gain` in devicetree; `referenceVoltage` is ignored | Zephyr configures channels from devicetree, not at runtime |
| Timer | Polled `timeout()`, restarts from "now" | `Logic` stays unchanged. Rejected: a `k_timer` callback (more idiomatic, but changes the interface). |
| Serial | Our own command parser kept | `Logic` stays unchanged on both platforms. Rejected: Zephyr's shell (`Logic` would change). |
| Serial input | An interrupt moves received bytes into a 256-byte ring buffer (`CONFIG_UART_INTERRUPT_DRIVEN`, `CONFIG_RING_BUFFER`) and wakes a receive thread (`serial_rx`, cooperative, above the main thread), which sorts them: text into a second 256-byte ring buffer that `readLine()` reads (and echoes), SMP frames straight to fuz (see *SMP on the console*). Polling (`uart_poll_in`) on the Nano (`zephyr/app/boards/arduino_nano_esp32_procpu.conf`) and for a UART without the interrupt API | Polled once per loop (10 ms), the Nucleo's UART, which holds one received byte, kept only the last byte of each 10 ms (see [Measurements](report/material.md#measurements)): a command sent at once arrived garbled (`help` as `hhhh…`). The USB serial ports (Nano, Daisy) buffer, and typing is slow enough, so it only showed with the Nucleo's hardware test. On the Nano's USB-Serial/JTAG, receive by interrupt took no input at all: the PC's first write timed out, so the CI test and `tio` hung (the cause in Zephyr's driver is not known). The receive thread: while the main thread printed (`status`, ~470 B, ~40 ms with `uart_poll_out`), nothing emptied the 256-byte buffer, which an upload filled in ~22 ms, so bytes of an SMP frame were dropped and the upload stopped with a timeout (the firmware update demo app, `status` during an upload, Nucleo). With the thread, input no longer depends on the main loop. Verified: `status` sent during an upload, the upload finishes and the replies come during it, Nucleo; the Nano (polling) and the Daisy build (see [Verification](report/material.md#verification)). Rejected: sending the test's commands slowly (would hide the bug from the test); receive by interrupt on the Nano (took no input); a larger buffer (only a margin: a longer print brings the bug back); output by interrupt (the Nano's USB-Serial/JTAG takes no interrupts; see *SMP on the console*). Verified: commands sent at once and `tools/hil/p02_test.py`, Nucleo and Daisy; `p02_test.py` with polling, `arduino_nano_esp32/esp32s3/procpu` (see [Verification](report/material.md#verification)). |
| Watchdog | The board's alias `watchdog0` – `wdt0` (Timer Group 0) on the Nano, the IWDG on the Daisy Seed – with `WDT_FLAG_RESET_SOC`, `window.min = 0`; reset cause from `hwinfo_get_reset_cause()` (`CONFIG_HWINFO`) | Zephyr's ESP32 driver uses two stages with the same time (interrupt, then reset), so the Nano restarts after about **twice** the timeout (~6 s instead of 3 s). `window.max = timeoutMs / 2` would make it match ESP-IDF. The Daisy's IWDG is not tested yet (see the Daisy's open items) |
| Board in `status` | `factory::Zephyr` returns `CONFIG_BOARD` and `CONFIG_BOARD_TARGET`; `Logic` prints them with the platform (three methods on `factory::Interface`, not a struct) | Each new board gets the right name without code changes. The board target shows the build variant (Daisy: `ram_load` or not); the platform tells ESP-IDF and Zephyr apart on the Nano |
| NVS | Settings subsystem (NVS backend) | String keys like ESP-IDF. The namespace is the key prefix (`user_settings/blink_state`). Every write goes to flash at once, so `autoCommit`/`commit()` have no effect. Rejected: the raw NVS API (numeric IDs). |
| Output from `Logic` | `mySerialDriver->print()`, with `std::snprintf` for lines with numbers | `<iostream>` (streams and locales) cost most of P02's flash: removing it took the Nucleo from ~206 to ~48 KB (see [Measurements](report/material.md#measurements)). Zephyr logging would be a further improvement. Rejected: `std::cout`. |
| Bootloader | MCUboot on every board (`zephyr/app/sysbuild.conf`, build with `--sysbuild`), signed images (see *Signed images*); swap using offset on the Nucleo and the Nano (`zephyr/app/Kconfig.sysbuild`), RAM load on the Daisy (its board's `Kconfig.sysbuild`) | The same ground on all boards. Swap using offset can roll an update back: the new image is written one sector into slot 1, so MCUboot swaps without first moving slot 0 one sector, about a third fewer flash writes per update than swap using move, and MCUboot's docs prefer it. Cost: an update is written one sector in and padded to the slot minus one sector, so slot 1 is one sector larger (see *Slot sizes for swap using offset*); after a swap the old image is at the start of slot 1, so whatever reads the header in slot 1 must look in both places. The update demo (test, then revert) is in `docs/platform_zephyr.md`. The mode is set per board in `Kconfig.sysbuild`. Not on ESP-IDF, which has its own bootloader. Rejected: one mode for all boards in `sysbuild.conf` (would override the Daisy's RAM load); overwrite only, the Nano's default (no rollback); swap using move, used first (#91: moves slot 0 one sector first, more writes); swap using scratch (no scratch partition, and it wears the most). Verified: the update demo with swap using offset (and before it with swap using move), Nucleo and `arduino_nano_esp32/esp32s3/procpu`; with the default modes, before swap using move: P02 boots through MCUboot, and `hang` restarts it through MCUboot with the watchdog as the reset cause, Nucleo and `arduino_nano_esp32/esp32s3/procpu` (see [Verification](report/material.md#verification)); Daisy, see its board definition's `AGENTS.md`. |
| Signed images | ECDSA P-256 on every Zephyr board, with P02's own key `signing-key.pem` at the repository root (not committed, `.gitignore`); `zephyr/app/Kconfig.sysbuild` chooses `BOOT_SIGNATURE_TYPE_ECDSA_P256` and `BOOT_SIGNATURE_KEY_FILE` when the file is there, otherwise `BOOT_SIGNATURE_TYPE_NONE`, and `zephyr/app/sysbuild.cmake` warns; CI writes the file from the repository secret `P02_SIGNING_KEY` in the three Zephyr build jobs. The key is given to the maintainers directly, not through the repository | Only our own images should start after a firmware update, and MCUboot's own sample key (`root-ec-p256.pem`) is public, so anyone could sign with it. ECDSA P-256 runs on MCUboot's bundled TinyCrypt, without mbedTLS, and is the curve most likely to have a hardware accelerator. The choice is in `Kconfig.sysbuild`, which sysbuild reads before the boards' own files, so it overrides the Daisy board's `BOOT_SIGNATURE_TYPE_NONE` (the board definition keeps its own default for other projects); a value in `sysbuild.conf` would override the choice between signed and unsigned. Unsigned without the key, so that a new clone or a fork still builds. Cost: MCUboot from a signed build refuses an unsigned image, so a build without the key does not start on a board whose MCUboot came from a signed build (flash both); the key is read when the build directory is configured, so after adding it, build with `-p always`; MCUboot grows by ~4 KB (Nucleo 30.5 of 48 KB, Daisy 65.9 of 128 KB). Rejected: RSA (needs the mbedTLS module, not in `west.yml`); Ed25519 (newer in MCUboot, rarely accelerated); MCUboot's sample key (public); stopping the build without the key (a fork or a new clone could not build); a warning from Kconfig (Zephyr stops the build on a Kconfig warning). Verified: signed with our key, `imgtool verify` passes with it and finds no signature for MCUboot's sample key, `nucleo_g0b1re`, `arduino_nano_esp32/esp32s3/procpu`, `daisy_seed/stm32h750xx/ram_load`; without the key, an unsigned build with the warning, `nucleo_g0b1re`; on the board, MCUboot with P02's key keeps v1 running when the image in slot 1 is signed with another key, and starts and keeps a v2 signed with P02's key, `nucleo_g0b1re` (see [Verification](report/material.md#verification)). Not yet tested: an unsigned image, and the Nano and the Daisy on the board. |
| Slot sizes for swap using offset | `slot0_partition` one sector smaller than `slot1_partition`, the sector after slot 0 not used: Nucleo 198 / 200 KB (2 KB unused at 0x3D800), Nano 1340 / 1344 KB (4 KB unused at 0x16F000); slot 1 unchanged; in `zephyr/app/partitions/<board>.overlay`, which `zephyr/app/sysbuild.cmake` gives to both MCUboot and P02 when the mode is swap using offset | An update is written one sector into slot 1 and needs room for its trailer there, so with equal slots P02 could use one sector less than slot 0, and nothing in the build said so: MCUboot's sysbuild code leaves the sector out of P02's `CONFIG_ROM_END_OFFSET` (a `#todo`), and the ESP32-S3 linker does not use that limit at all. With slot 0 one sector smaller, P02 can fill slot 0, the linker limit is right on Cortex-M, and the update is padded to the size of slot 0. MCUboot's `docs/design.md` names this layout the most space-efficient. MCUboot accepts only equal slots or exactly one sector more in slot 1 (`boot_slots_compatible()` in `swap_offset.c`, otherwise `Cannot upgrade: not a compatible amount of sectors`). Only slot 0 changes, so `boot_partition`, `storage_partition` (settings kept), P02's start address and the update demo's slot 1 addresses stay. One file for both images, so MCUboot and P02 cannot disagree. Rejected: the sector moved from slot 0 to slot 1 (first version of #108: two sectors' difference, so MCUboot refuses every update; CI does not write slot 1, so it did not show); `storage_partition` 2 KB smaller on the Nucleo (moves it, settings lost); slot 1 moved into the Nano's unused flash above 4 MB (a larger change to Espressif's layout); `sysbuild/mcuboot.overlay` (sysbuild uses it instead of MCUboot's own board overlays, for every board, the Daisy included). Verified: build, both images' `zephyr.dts`, and the update demo (test, then revert), Nucleo and `arduino_nano_esp32/esp32s3/procpu` (see [Verification](report/material.md#verification)). |
| Image size check | `tools/check_image_size.py`, run by sysbuild after every build with MCUboot (`zephyr/app/sysbuild.cmake`, target `p02_image_size_check`): header + code + TLVs (the TLVs' size read from the TLV areas after the code, as MCUboot reads the image) must fit in slot 0 − MCUboot's trailer, in slot 1 − the trailer (for swap using offset also − one sector, where an update is written), and for RAM load in MCUboot's RAM for the image from the header's load address (as MCUboot checks it), as must P02's code, data and stacks there (the app ELF's sections from the start of that RAM to the end of the app's `zephyr,sram`); the trailer is `ROM_END_OFFSET` minus MCUboot's fixed TLV estimate by signature type (40 B without a signature; `tlv_estimate()`, the table from `mcuboot/boot/zephyr/CMakeLists.txt`); otherwise the build fails with the limit and the bytes over. For swap using offset, also the slots' sectors: the same sector size, and slot 1 exactly one sector more than slot 0 (our layout, `zephyr/app/partitions/<board>.overlay`) | The linker only checks slot 0, and only on Cortex-M: the ESP32-S3's linker script does not use `ROM_END_OFFSET`, and for swap using offset MCUboot's sysbuild code leaves the sector out of it (a `#todo`), so with equal slots an update could link, sign and then be refused by MCUboot. `imgtool` checks only against the whole slot, with its own trailer estimate. With other sector counts MCUboot refuses every update (`Cannot upgrade: not a compatible amount of sectors`), which neither the build nor CI shows, since CI never writes slot 1: #108's first layout (99 / 101 sectors) was found only in review. The real TLVs, not MCUboot's estimate: the estimate leaves out our own TLVs (e.g. board, product), and in RAM load MCUboot copies the TLVs into RAM too. Code, data and stacks too for RAM load: they share MCUboot's RAM, which is set in `mcuboot.conf` apart from the app's `zephyr,sram`, so the two can drift apart without the linker noticing. Cost: `tlv_estimate()` copies MCUboot's table, so a change there must be made here too (a `ROM_END_OFFSET` smaller than the estimate stops the build). Rejected: MCUboot's own rule, which also allows equal slots (slot 0's last sector never used, and the layout could drift from ours unnoticed). Reads the build's own files (devicetree, Kconfig, signed image), so it follows any layout or mode without changes. Rejected: a fixed `ROM_END_OFFSET` through a sysbuild module hook (works on Cortex-M only; the ESP32-S3 ignores it); a check in the docs only (nothing stops the build). Verified: passes on `nucleo_g0b1re`, `arduino_nano_esp32/esp32s3/procpu` and `daisy_seed/stm32h750xx/ram_load`; a slot 0 too small for P02 fails the build with the bytes over, `arduino_nano_esp32/esp32s3/procpu` (its linker does not catch it); #108's first layout (99 / 101 sectors) fails the build with the sector counts, `nucleo_g0b1re`; unit tests (`tools/test_check_image_size.py`, fake build directories) for each limit, the sector counts and the TLVs (our own TLVs over the estimate fail in slot 0; the TLVs in RAM load), run in CI job `unit-tests`; the TLVs read from the signed image (40 B, a SHA256 hash), `daisy_seed/stm32h750xx/ram_load`; with MCUboot's RAM shrunk to 140 KB, the build fails on code, data and stacks, which the image alone and the linker passed, `daisy_seed/stm32h750xx/ram_load` (see [Verification](report/material.md#verification)). |
| Build directories | P02 in `zephyr/app/build/<board>` (`arduino_nano_esp32`, `daisy_seed`, `nucleo_g0b1re`); Zephyr's samples in `<sample>_build` at the root (`hello_world_build`); CI one directory per build in `build-zephyr/` | A build for one board does not overwrite another's. Before MCUboot, P02 built in `zephyr/app/build` and the Daisy in `zephyr/app/daisy_seed_build`; delete both once (`rm -rf zephyr/app/build zephyr/app/daisy_seed_build`). Rejected: one build directory per application (a build for one board overwrote another's). |
| Tests of the Zephyr drivers | Ztest, one app per driver in `zephyr/tests/drivers/<name>/`, run by Twister on `native_sim/native/64`; CI job `zephyr-tests` on GitHub's machines | GoogleTest cannot build `driver/*/zephyr.cpp`, which includes Zephyr's headers. On `native_sim` the drivers run on Zephyr's real subsystems with simulated hardware (`storage_partition` in a simulated flash), without a board or a runner. The tests in an app share the simulated flash, so each test erases its namespaces first. Rejected: `native_sim` without `/native/64` (32-bit; needs `gcc-multilib`); the Zephyr drivers tested only through the hardware tests (whole P02 at once, needs a runner with the board). Verified: the NVS tests fail when `fullName()` leaves out the namespace, `native_sim/native/64` (see [Verification](report/material.md#verification)). |
| Firmware update module | Its own repository, [firmware-update-for-zephyr](https://github.com/sigmundrulle/firmware-update-for-zephyr) (the Zephyr module `fuz`, Firmware Update for Zephyr: `CONFIG_FUZ`, `fuz_*`), as a git submodule in `modules/fuz`; `zephyr/app/CMakeLists.txt` adds it to `ZEPHYR_EXTRA_MODULES` (Zephyr only finds west projects by itself) and `prj.conf` enables `CONFIG_FUZ`, except on the Daisy (`zephyr/app/boards/daisy_seed_ram_load.conf`) | The module is meant for more products than P02 and is delivered on its own, so it knows nothing of P02. Enabled from the start so CI builds it into P02 on the Nucleo and the Nano. P02 calls its functions only through `boot::Zephyr` (A2), which the factory creates with `CONFIG_FUZ`; without it, the factory creates the stub, which says that firmware update is not supported. Off on the Daisy: fuz does not support RAM load (`depends on !MCUBOOT_BOOTLOADER_MODE_RAM_LOAD`), and the plan leaves the Daisy out of the first version. Rejected: building it in this repository and moving it out later (the plan's first choice, see `docs/plans/p02_fw_update/flow_en.md`); `CONFIG_FUZ=y` on the Daisy too (a Kconfig warning in every build). Verified: P02 builds with the module's API (`2b75632`) on the Nucleo and the Nano, and without the module on the Daisy; with `boot::Zephyr`, the update demo on the Nucleo reverts without `confirm`, keeps v2 with it and shows the version in slot 1 (`ee734f2`; its SMP transport is built in but not used until B3) (see [Verification](report/material.md#verification)). |
| SMP on the console | `serial::Zephyr` passes a line that starts with an SMP frame's first byte (`0x06`, `0x04`) to `fuz_receive_smp_frame()` instead of returning it from `readLine()`, without echoing it, from its receive thread (or from `readLine()` when polling, see *Serial input*); `fuz_init()` in its constructor gives fuz `writeSmpFrame()` for the responses; all output (`print()`, the echo, the responses) goes through `write()`, which holds a `k_mutex` while it writes; only with `CONFIG_FUZ_SMP` (not on the Daisy) | SMP and text commands share the one serial port, as the plan has it (`docs/plans/p02_fw_update/flow_en.md`). fuz writes its responses from mcumgr's thread (priority 3), and `Logic`'s main thread (priority 0) can preempt it, so without the mutex a `print()` could end up inside a frame; fuz asks for each frame to be written in one piece. Cost: `Logic` can wait about 11 ms while a frame is written at 115200 baud, far below the watchdog's 3 s; `k_mutex` passes its priority on, so mcumgr's thread is not held up. fuz copies each frame, so no aligned copy is needed here. P02 turns on mcumgr's command groups itself (see *mcumgr's command groups*). Rejected: an output buffer emptied by a TX interrupt (the plan's first choice: more code, and the Nano reads by polling, as its USB-Serial/JTAG took no input by interrupt). Verified: `os echo` (with `CONFIG_MCUMGR_GRP_OS` and `_ECHO` added for the test), 3 B, 200 B (several frames) and 20 in a row, and `help`, `status` before and after, `nucleo_g0b1re`; the Nano and the Daisy build (see [Verification](report/material.md#verification)). |
| mcumgr's command groups | In `zephyr/app/prj.conf`: `MCUMGR_GRP_IMG` (upload to slot 1, test, confirm, state read), `MCUMGR_GRP_OS` (reset, echo), `MCUMGR_GRP_OS_MCUMGR_PARAMS` (the client reads the buffer size), `IMG_ERASE_PROGRESSIVELY`; off again on the Daisy (`zephyr/app/boards/daisy_seed_ram_load.conf`, fuz off) | fuz turns on no command group and leaves them to the product, and the plan puts them in `prj.conf` (`docs/plans/p02_fw_update/flow_en.md`, *mcumgr in the build*). The parameters, so `smpmgr` asks for the buffer size instead of waiting 2 s for an answer; erasing sector by sector, so the first upload request does not erase all of slot 1 at once and run past the client's 2 s timeout. Since fuz `68c27d1` (fuz #33), `os reset` waits for `Logic`'s shutdown (A3): fuz's reset hook holds the restart until `setReadyForRestart()`, or answers `busy` after `CONFIG_FUZ_RESET_READY_TIMEOUT_MS` (1.5 s); not yet tested on a board. Cost: one gap in fuz until it fills it: a client can confirm the running image over SMP before the self-test (fuz's `docs/user/setup.md`). Confirming slot 1 before it has run stays refused (`MCUMGR_GRP_IMG_ALLOW_CONFIRM_NON_ACTIVE_SLOT=n`, fuz's default). Rejected: waiting for fuz's reset hook before turning on the os group (no restart over SMP until then). Verified: v2 uploaded with `smpmgr image upload` (66.6 KB in ~18 s), `image state-read` and P02's `status` show it in slot 1, marked for test with `image state-write <hash>`, `os reset` starts it as a test, `confirm` in `tio` keeps it after a watchdog restart, `nucleo_g0b1re`; the Nano and the Daisy build. Not yet tested: confirm over SMP, a revert after an SMP update, the Nano on hardware (see [Verification](report/material.md#verification)). |
| Self-test after an update | Simulated: when the running image is not confirmed (started as a test) and the board has firmware update, `Logic` reads the stored self-test behaviour; `pass` and `fail` print `Self-test running (simulated): passes|fails in 5 s` and, after `SelfTestDurationMs` (5 s, a second timer from the factory), confirm (`boot::Interface::confirm()`) or print `Self-test failed: restarting, the previous version comes back`, shut down and revert (`revert()`); `skip` prints that nothing is decided. A `confirm` or the new `revert` command in the 5 s decides and stops it; a restart request stops it (`shutDown()`), and a declined restart starts it again (the image is still being tested); after `hang` it gives no result (a hung program must not confirm: the watchdog's restart reverts); a revert that returns continues with the stored settings, as a declined restart (A3); with `by_client`, a passed self-test says that it waits for the client instead of printing `confirm`'s refusal | A real self-test checks what the product controls (actuators move and the sensors see it, connected devices answer); P02 controls nothing like that, and the demo app only needs the outcome, so a simulation is honest about what it is. 5 s: long enough to see the new image run in the demo, well within fuz's 20 s time limit in the demo builds. The timer from the factory, so the host tests set the time (`timer::Stub::simulateTimeout()`). Rejected: the plan's "came up and runs" check (drivers, ADC, NVS, the loop for 10 s; catches little more than the watchdog, and is not what a product would check, see `docs/plans/p02_fw_update/flow_en.md`); counting loop passes for the time (a pass that handles a command does not sleep); a result after `hang` (found in review: with `pass` the self-test confirmed before the watchdog restarted, as the Nano's takes ~6 s, more than the 5 s). Verified: host tests (`tests/source/logic/test_logic_self_test.cpp`); builds for `nucleo_g0b1re`, `arduino_nano_esp32/esp32s3/procpu` and ESP-IDF; `fail` reverts, `pass` confirms, `pass` + `hang` gives no result, `nucleo_g0b1re` (see [Verification](report/material.md#verification)). `fail` reverts, `arduino_nano_esp32/esp32s3/procpu` (see [Verification](report/material.md#verification)). Not yet tested: `pass` and `hang`, the Nano |
| Memory layout in the docs | Tables printed by `tools/flash_layout.py` from a sysbuild build and pasted into the board documents (partitions, from the app's `edt.pickle`) and the P02 board documents (P02 in its slot); terms and modes in `docs/boards.md`. P02's size and limits come from `check_image_size.measure()`, the function the build's *Image size check* uses: header + code + TLVs against the smallest limit, and which limit that is; for RAM load also P02's code, data and stacks in MCUboot's RAM (the app ELF's sections) | Today only the Daisy's layout could be read without the devicetree, and header and end reservations were documented nowhere. One calculation for the build and the docs, so the tables show the limit the build enforces: the script's first version computed its own (slot − `ROM_END_OFFSET`, with MCUboot's TLV estimate instead of the real TLVs), which agreed only while our TLVs equal the estimate. The script only shows the room; the build stops a P02 that does not fit. Rejected: tables written by hand (go stale when a partition or the mode changes); a limit of its own in `flash_layout.py` (could drift from the build's). Verified: the first version's maximum and P02's size (header + code) equaled the linker's FLASH region and use, Nucleo, with swap using move and swap using offset; with `measure()`, they equal the size check's on all three boards; RAM use equals the linker's, Daisy; unit tests (`tools/test_flash_layout.py`) for the partition table and for the P02 table showing the size check's limits, run in CI job `unit-tests` (see [Verification](report/material.md#verification) and [Measurements](report/material.md#measurements)). |
| ESP-IDF and Zephyr in one repository | Yes | The shared logic is built for both in CI; reorganise (`common/`, `esp-idf/`, `zephyr/`) if the ESP-IDF build is dropped |

### Pitfalls and lessons learned

#### West workspace

* `west init -l` makes the *parent* of the repository the workspace (`~`), which collides with other
  workspaces. `tools/zephyr_setup.sh` writes `.west/config` with `path = .` instead.
* `name-allowlist` fetches only `hal_espressif` (~800 MB instead of several GB).
* `path-prefix: deps` also applies to the zephyr project itself: declare it as `path: zephyr`
  (→ `deps/zephyr`); `path: deps/zephyr` ends up in `deps/deps/zephyr`.
* The SDK is per user (`~/zephyr-sdk-<version>`), not per workspace.
* A build directory remembers the Zephyr it was made with. After changing workspaces, delete it.
* IDE extensions that "set up Zephyr" may create their own workspace and rewrite `.west/config`. Point
  them at the existing workspace, or check `.west/config` afterwards.

#### Board and devicetree

* The Nano's LEDs, GPIO numbers, strapping pins, `gpio0`/`gpio1` and ADC numbering are in its board
  definition: [`doc/index.md`](zephyr/boards/arduino/nano_esp32/doc/index.md) and [`AGENTS.md`](zephyr/boards/arduino/nano_esp32/AGENTS.md).
* When copying another board, change **every** board-specific value: copied SPI pinctrl landed on the
  I2C pins and nothing complained.
* **Disabled nodes are not checked against their bindings.** Errors only show when a node is enabled –
  test the board with each bus `okay`.
* **Label, node name and alias** – `p02_led: led-d6 { ... }`, `aliases { p02-led = &p02_led; }`:
  label (`_`) for `&p02_led` in devicetree, node name (`-`) for description, alias (lowercase, `-`) for
  `DT_ALIAS(p02_led)` in code. Name aliases after the **role**, not the pin.
* **App overlays** in `zephyr/app/boards/` are named after the full target, `/` → `_`
  (`arduino_nano_esp32_procpu.overlay`), or the same without the SoC (`<board>_<variant>.overlay`) –
  **not** the bare board name: `arduino_nano_esp32.overlay` is silently ignored. A board overlay replaces
  `app.overlay`. Check the `Found devicetree overlay:` line in the build output.
* **Arduino R3 header indexes start with A0–A5**: `<&arduino_header 6 ...>` is **D0**, not D6. Use the
  names from `arduino-header-r3.h` (`ARDUINO_HEADER_R3_D6` = 12) and check the index in
  `build/zephyr/zephyr.dts`. Caught on the Nucleo-G0B1RE before flashing. The Nano's overlay writes
  `<&arduino_nano_header 6 ...>`; whether its header starts at D0 has not been checked.
* New nodes go inside `/ { }`; changing an existing node (`&adc1 { }`) is written at the top level.
* A node with the same name as one in the board is **merged** into it; give the app's wiring its own
  parent (`p02-leds`).
* The same property twice in a node is not an error – the last one wins.
* Read the **first** line of a devicetree error; a missing `;` is reported on the line after.

#### Kconfig and CMake

* No spaces around `=` in `prj.conf`, and end the file with a newline.
* Board defconfig = what every app needs; `prj.conf` = what this app uses.
* `CONFIG_SETTINGS_NVS` does not need to be set: the backend defaults to NVS when `CONFIG_NVS` is on.
* `BOARD_ROOT` and `EXTRA_DTC_OVERLAY_FILE` must be set **before** `find_package(Zephyr)`.
* **The ESP32-S3's linker script ignores `CONFIG_ROM_END_OFFSET`**: its `FLASH` region is the whole 16 MB
  (`len = 16777216 - 0x80` in `linker.cmd`), so on the Nano only the build's size check stops a P02 too
  large for its slot (see *Image size check*).
* `-Dapp_CONFIG_ROM_END_OFFSET=...` is silently overridden by MCUboot's sysbuild hook.
* Every `.cpp` must be in `target_sources` – a missing one is a **linker** error
  (`undefined reference to ...`), not a compiler error.
* `.gitignore` ignores files without an extension – Zephyr's `Kconfig` and `*_defconfig` are excepted.
  Build from a fresh clone before opening a PR.

#### C++ on Zephyr

* `CONFIG_CPP`, `CONFIG_STD_CPP17`, `CONFIG_REQUIRES_FULL_LIBCPP`, and `CONFIG_POSIX_API` for
  `std::this_thread::sleep_for` (otherwise `undefined reference to 'usleep'`, `sleep`, `gettimeofday`).
* No `std::cout` (`<iostream>`): it costs ~160 KB of flash on the Nucleo (see [Measurements](report/material.md#measurements)). Print through the serial driver, with
  `std::snprintf` for numbers; a `std::string_view` needs `%.*s`, since it is not null-terminated.
* `sleep()` takes **seconds**. Use `std::this_thread::sleep_for(std::chrono::milliseconds(...))`
  (`<thread>`, `<chrono>`); `usleep` gives header conflicts between Zephyr's POSIX headers and picolibc.
* `printk` formats must match the type (`%lld` + cast for `int64_t`); no `%f` by default.
* A C callback can be a lambda **without capture** (`[]`); pass data through the `void* param` argument.
* Keep signed return values signed (`ssize_t`); `const size_t n{ssize_t_value}` is a narrowing error
  with `{}` – which is the point of `{}`.

#### Drivers

* Zephyr calls return negative error codes. Store them in an `int` before converting to `bool`, or an
  error becomes `true`.
* ADC: `buffer_size` in `adc_sequence` is in **bytes**; `adc_raw_to_millivolts_dt` needs an `int32_t`.
* NVS: Settings stores raw bytes, so `set<T>`/`get<T>` are `&value, sizeof(T)` with
  `static_assert(std::is_integral_v<T>)`. `eraseAll()` collects the keys with
  `settings_load_subtree_direct()` first and erases them afterwards.
* P02 only saves on the `store` command – a changed `period` is not kept after a reset by itself.

#### USB console (usbipd/WSL)

* RESET re-enumerates USB, and usbipd has to re-attach the board to WSL: ~6 s on the Nano, and the boot
  output was lost. A watchdog restart kept USB connected (see [Verification](report/material.md#verification)).
  `CONFIG_BOOT_DELAY=1000` keeps P02's boot output after `west flash`, and the monitor is started right after
  it. Whether `west flash`'s reset also re-enumerates USB is not known. With a slower usbipd, add a
  `sleep` before the monitor (see [Troubleshooting → Setup](#setup-wsl-usb-serial)).
* The monitor is `tio`, not `miniterm`: `tio` waits for the port and reconnects after every reset. `miniterm`
  crashed when the board left USB (RESET pressed), and as it still held `/dev/ttyACM0`, the board came back as
  `/dev/ttyACM1`. The fixed names from `tools/udev/99-p02.rules` (`/dev/tty_daisy_seed`,
  `/dev/tty_arduino_nano_esp32`) do not change. Exit `tio` with `Ctrl+T`, `q`; quit it before `west flash` or
  `smpmgr`, which need the port to themselves.
* **The first command after opening the monitor had junk in front of it** ("unknown command"
  with e.g. `Zephyr` in it), seen with `tio` and `miniterm`. Cause: Linux gives a tty `ECHO` on by default.
  On quit, `tio` restores the settings it found at open (`ECHO` on) and then closes the port; in between,
  the output P02 keeps printing (timer debug lines) is sent straight back. P02 takes it as input, and the part
  after the last line break stays in `serial::Zephyr::readLine()`'s buffer, in front of the next command.
  Shown on the Daisy with a test that restores the settings like `tio` before closing: with `ECHO` restored,
  `help` was read as `Zephyr timer timZephyr timer timhelp`; with `-echo`, as `help`. Opening the port was not
  the problem (a clean `help` even with `ECHO` on). The same echo is behind smpmgr's
  `Frame could not be parsed` when P02 runs. Fixed twice: `tools/udev/99-p02.rules` sets `-echo` on both
  ports when the board appears (Linux keeps it until the board disconnects); this leaves one echo when the
  rule's own `stty` opens the port, seen as junk in the first command after a power cycle. So
  `serial::Zephyr::readLine()` also drops its input when DTR goes high, i.e. a monitor opens the port
  (`CONFIG_UART_LINE_CTRL`; CDC ACM only, the Nano's USB-Serial/JTAG reports no DTR). Verified: clean
  first commands with `tio`, Daisy (see [Verification](report/material.md#verification)). The Nano still shows
  `!help` when `tio` is already waiting while the board attaches: udev creates the symlink before the rule's
  `stty` runs, so `tio` can open the port with `ECHO` still on, and a `!` the Nano sends at that point (source
  unknown; P02 does not print it) comes back. Opening `tio` after the attach is complete avoids it; the Nano
  cannot drop the input itself (no DTR).

---

## Firmware update demo app (work in progress): design decisions

A desktop app on the PC for showing firmware updates on the boards (branch `feature/fw-update-demo-gui`). Mockup: https://claude.ai/artifact/43NmPCdXVcXpwTaARvbb4A

| Decision | Choice | Why |
|---|---|---|
| Two apps | This one in P02 (`tools/fw_update_demo/`), with P02's features; a more limited one in fuz later, with only what SMP and fuz offer. P02's first | P02 depends on fuz, not the other way round, and fuz knows no product. P02's first because it is needed soon; moving code to fuz later is accepted. Rejected: one app in fuz (would carry P02's commands); a repository of its own (another repository to keep in step, while only P02 uses it). |
| Code that can move to fuz | The SMP and serial-port part in its own module that imports nothing from P02 | So it can move to fuz without a rewrite |
| Toolkit | Python with Tkinter; `smpclient` (in `.venv`) for SMP, whose serial transport also separates P02's text from SMP frames (`read_serial()`) | `smpclient` is Python; Tkinter comes with Python. Rejected: `smpclient`/`smpmgr` alone (no GUI to show) |
| Demo builds | `tools/fw_update_demo/build_demo.sh <board> <version> <mode> [<signature> [<bootloader>]]`, or `all` for the list in `demo_builds.conf`; folder `zephyr/app/build/<board>_v<version>_<mode>[_<signature>][_boot_wdt]` (no suffix for `none` and `plain`). The list, for the Nucleo and the Nano: v1.0.0 and v2.0.0 in the confirm modes, unsigned and signed, and a v1.0.0 with MCUboot's watchdog | One P02 built with options, as the update demo builds v2 (`-Dapp_…`), not separate apps. v1 in two modes, as the running image's confirm mode decides what the client may do. `at_boot` left out: it never runs as a test. The GUI does not build (needs the Zephyr environment). Rejected: commands in the docs (folder names go wrong); a Build button |
| Signed demo builds | A fourth column in `demo_builds.conf`: `none` (`sysbuild.conf`'s `SB_CONFIG_BOOT_SIGNATURE_TYPE_NONE`), `demo_key` (`-DSB_CONFIG_BOOT_SIGNATURE_TYPE_ECDSA_P256=y` with MCUboot's `root-ec-p256.pem`, so the build's MCUboot checks signatures, with TinyCrypt), `other_key` (the same with `zephyr/app/build/demo_other_key.pem`, made by `imgtool keygen` on first use, never committed). The GUI reads the signature from the image's TLVs (a signature TLV, the key hash) and the key's name from the build's `CONFIG_MCUBOOT_SIGNATURE_KEY_FILE`, and shows the same names as `build_demo.sh` (`none`, `demo_key`, `other_key`). The card concludes the bootloader from the demo build in slot 0: an unsigned image there means MCUboot checks no signature (it checks slot 0 at every start); a signed one, that it probably checks signatures, if it was flashed with that build (`west flash` writes MCUboot and P02 together); unknown when the hash in slot 0 fits both a signed and an unsigned demo build (see *Board state*) | Shows what signing gives: flashed from a `demo_key` build, MCUboot refuses to start an unsigned or `other_key` image. ECDSA P-256 with TinyCrypt needs no mbedTLS (see *Bootloader*); MCUboot grows from ~26 to ~30 KB on the Nucleo (48 KB `boot_partition`). The demo key is public: a demo of signing, not secure boot. Only `by_product` signed, to keep the list short. Three signatures are enough: unsigned, the right key and a wrong one. Rejected: a key committed to the repository (a private key in git, even for a demo); P02's own key (`signing-key.pem`) as a fourth signature (not committed, so others cannot build it, and it needs an MCUboot signed with it from `feature/signed-images`); MCUboot's shared data passed on by P02 over SMP for the bootloader (the only sure way, but changes to MCUboot's configuration, P02 and perhaps fuz; later, if needed); signing only P02 with MCUboot unchanged (no difference to show). Verified: the `demo_key` image passes `imgtool verify`, `nucleo_g0b1re`; MCUboot from a `demo_key` build does not start an unsigned v2, and v1 keeps running, `nucleo_g0b1re` (see [Verification](report/material.md#verification)) |
| MCUboot's watchdog in a demo build | A fifth column in `demo_builds.conf`: `plain` (the default) or `boot_wdt` (`-Dmcuboot_CONFIG_WATCHDOG=y`, `BOOT_WATCHDOG_SETUP_AT_BOOT`, `BOOT_WATCHDOG_INSTALL_TIMEOUT_AT_BOOT`, `BOOT_WATCHDOG_TIMEOUT_MS=10000`; folder suffix `_boot_wdt`); one v1 `by_product` unsigned per board | An image that hangs before P02 starts its own watchdog (one for another board: MCUboot checks only the hash, so it starts it) is otherwise never restarted: P02 starts the watchdog, and a reset stops it again, and fuz's time limit needs fuz running. With MCUboot's watchdog running, such an image is restarted and MCUboot reverts. 10 s: within the Nucleo's IWDG (~32 s at most, MCUboot's default 5 min would fail to install), and long enough for P02 to start its own (MCUboot feeds it during a swap); P02 then sets its own time limit on the same watchdog (the STM32 IWDG takes new values while running; the ESP32 driver initialises its own). On the Nano the ESP32's two stages give about twice the time (see *Watchdog*). Rejected: turning it on in `sysbuild.conf` for every build (a demo choice first; MCUboot's default would not install on the Nucleo). Verified: both builds, and MCUboot's `.config` has the options, `nucleo_g0b1re` and `arduino_nano_esp32/esp32s3/procpu`. Seen: a Nucleo image uploaded to the Nano passes upload, test and restart, and the Nano's MCUboot (Espressif's port) stops at `Load header magic verification failed. Aborting` before starting it (see [Verification](report/material.md#verification)). Not yet tested: a `boot_wdt` MCUboot on the boards (P02 still starts and feeds; after `Aborting`, or a Nano image hanging on the Nucleo, the board is restarted and reverted) |
| Builds for another board | The card's *Only this board's* checkbox (on by default) next to *Demo build*; off, the other boards' builds follow the board's own and the files of unknown board. Upload accepts them; *Flash* still only the board's own | Shows what happens with an image for the wrong board while fuz has no board check (planned, fuz's `docs/user/signing.md`). On by default so the usual list stays short. Verified: a Nucleo build uploaded to the Nano with the box off, `arduino_nano_esp32/esp32s3/procpu` (see [Verification](report/material.md#verification)) |
| Finding demo builds | The GUI scans `zephyr/app/build/*/` and reads board target, version and confirm mode from each build's `.config`; *Add file…* for other images | Read, not guessed from file names |
| Flashing | A *Flash* button per card with CI's commands (OpenOCD `board/st_nucleo_g0.cfg`: erase, then `program` each `.hex`; esptool: `erase-region` per slot, then `write-flash` MCUboot at `boot_partition` and P02 at `slot0_partition`, `--after no-reset` until the last), both slots erased first (addresses from the demo build's `edt.pickle`, read with `check_image_size.load_edt()`), `storage_partition` kept; the GUI lets go of the port meanwhile (every board, as the board restarts anyway). The demo build flashed is kept per board in `zephyr/app/build/fw_update_demo_flashed.json`, so the *Bootloader* line names it instead of guessing from slot 0 (stale after a `west flash` outside the app) | A board in an unknown state can be reset to a demo build. Erasing the slots avoids MCUboot's old trailer bringing an old image back (see Troubleshooting). Rejected: erasing the whole chip (stored settings, such as the self-test behaviour, lost); erasing nothing (old trailer); `west flash` (needs the Zephyr environment, and does not erase the slots). Verified: a demo build flashed from the app, `nucleo_g0b1re` and `arduino_nano_esp32/esp32s3/procpu` (see [Verification](report/material.md#verification)) |
| Board state | Slots from SMP *image state-read* (version, hash, active, confirmed, pending, permanent); the demo build in each slot by matching hashes with the known images, all of them when several give the same hash (`matches()`: the slot names each, the countdown uses their time limit only if they agree); self-test behaviour from P02's `status`; refreshed after each GUI action and when P02's boot lines appear, no polling | What MCUboot will act on, and the same for any fuz product. The hash covers the header and the code, not the signature: a build signed and the same build unsigned have one hash, and builds whose options leave the code alike give the same bytes (`by_any` and `by_product` while fuz treats them alike), and SMP reports only the hash. Rejected: everything from `status` (P02 only, and not what MCUboot does); polling (fills the log); the first matching build (named `by_any` for a `by_product_demo_key` image, and concluded that MCUboot checks no signature); a version or a protected TLV per variant, so each variant has its own hash (changes the images; later, with the plan for what versions and TLVs carry). Verified: unit tests (`test_same_image`); with a `demo_key` v1 in slot 0 and no record of the flash, the *Bootloader* line says unknown, `nucleo_g0b1re` (see [Verification](report/material.md#verification)) |
| Slot 1 not reported | The card says that mcumgr does not report slot 1 (empty, or the previous image; P02's `status` shows which), without filling in the version from `status` | With swap using offset, mcumgr reads slot 1 one sector in, except while a test waits for a decision (`boot_get_image_start_offset()`, swap type *revert*). After a confirmed swap the previous image is at the start of slot 1, so mcumgr leaves the slot out of *image state read*, and cannot mark it for test either: it is uploaded again. Seen: confirm, then slot 1 "empty" while `status` showed it, Nucleo. Rejected: the version from P02's `status` (the user chose to only explain it) |
| Install after upload | *Test* and *Install permanently* (SMP image test / confirm of slot 1), always offered; the board's answer is shown | Shows what each confirm mode allows. A permanent install skips the self-test, which `by_product` is meant to stop (not yet enforced by fuz) |
| Time limit for a decision | Every demo build sets fuz's `CONFIG_FUZ_CONFIRM_TIMEOUT_MS=20000` (`prj.conf` keeps 0, no limit): unconfirmed after 20 s, fuz restarts and MCUboot reverts. The GUI reads the limit from the build's `.config` and counts down from P02's boot lines (about a second off). Later, possibly a third setting per demo build (a column in `demo_builds.conf`, a suffix such as `_t20`) | The countdown shows what the board does. 20 s is long enough to press a button and short enough to wait for in a demo. Rejected: a timer only in the GUI (the GUI decides, not the board, and stops when the GUI closes); no limit (nothing to show). Verified: a test image left unconfirmed is reverted after the time limit, fuz `adeed77`, `nucleo_g0b1re` and `arduino_nano_esp32/esp32s3/procpu` (see [Verification](report/material.md#verification)) |
| Daisy | Not in the GUI at first; later a card with the serial log, text commands and `status`, its update buttons offered like the others' and failing with the board's answer | No fuz and no SMP on the Daisy (RAM load), and it is flashed with `dfu-util` or MCUboot's serial recovery, not the GUI's commands |
| CI runners | The pausing in `tools/hil/runner_tio.sh` moves to `tools/hil/runner_pause.sh <board>… -- <command>` (pauses the runners, runs the command, resumes them on exit, the same PID check); `runner_tio.sh` uses it; the GUI is started with `tools/fw_update_demo/run.sh`, which pauses the Nucleo's and the Nano's runners | The PC is also the boards' CI runner, and a job fails on a port the GUI holds. Pausing needs `sudo`, which a terminal can ask for and a GUI cannot. Rejected: pausing by hand (forgotten, and a job fails); not pausing |
| SMP requests one at a time, text any time | A lock per board around SMP requests (upload, state read or write, reset); text commands are sent at once, also during an upload | smpclient matches each answer to the request waiting for it. Text during an upload first made P02 drop bytes of a frame: its 256 B receive buffer was emptied only by the main loop, which was busy printing `status` (~40 ms), and the upload stopped with a timeout, Nucleo. Fixed in P02 with a receive thread (see *Serial input*), so the app does not hold text back. Rejected: holding text back while an SMP request runs (hid the P02 bug, and the demo could not show text and SMP mixed) |
| Tests | Three parts: the model (standard library only: `.config`, `demo_builds.conf`, hashes, signatures, slot state, P02's lines), the SMP and port part (`smpclient`), the window (Tkinter). Unit tests for the model (`tools/fw_update_demo/test_*.py`) in CI job `unit-tests` (a line of its own: `discover -s tools` does not look in sub-folders); the SMP part and the window tested by hand on the Nucleo and the Nano, recorded in `report/material.md` | CI's unit tests have no `smpclient` and no display. Rejected: GUI tests on the boards in CI (needs the GUI to run without a screen; too much for a demo tool) |
| Confirm and revert of a test image | *Confirm as P02* (text `confirm`), *Confirm as client* (SMP image confirm), *Revert as P02* (text `revert`), *Revert as client* (SMP os reset: a restart without confirm; SMP has no reject), *Hang* (text `hang`: the watchdog restarts and MCUboot reverts). Always offered; the board's answer is shown | Shows who may decide in each confirm mode, and the watchdog as the safety net when nobody decides. The self-test behaviour: *Pass*, *Fail*, *Skip* in the P02 group send `selftest <behaviour>`, `store` and `status`, so it is kept over the restart that starts the update and the card shows it; `store` also keeps the blink state and period. Rejected: `selftest` without `store` (lost at the restart into the new image). Verified: *Revert as P02* during a `skip` test brings v1 back, `nucleo_g0b1re`; *Fail* from the app reverts v2 after 5 s, `arduino_nano_esp32/esp32s3/procpu` (see [Verification](report/material.md#verification)) |

---

## CI: design decisions

| Decision | Choice | Why |
|---|---|---|
| When CI runs | On every push, for the whole workflow; not on pull requests, except `submodule-check.yml` (pull requests to `main` that are not drafts, see *Do not touch*) | A pull request comes from a pushed branch, so CI has already run for its last commit, and the pull request shows those checks. Running on both would build and test every change twice – runner time and energy, and the hardware tests would flash the board twice. Side effect: a pull request from a fork never runs its code on our self-hosted runners. Cost: CI tests the branch, not its merge with `main`, so `main` is merged into the branch before a pull request is approved (see [docs/contributing.md](docs/contributing.md#workflow)). Rejected: push and pull requests (every change built and tested twice). |
| Hardware tests | Jobs on self-hosted runners, one runner per board (a PC with the board attached through usbipd), all as a user `ghrunner` without `sudo`, home folder and `/mnt/c` closed to it; one run at a time: flash the whole image CI built – ESP-IDF's bootloader, partition table and P02 (through `flash_args`), or MCUboot and P02 on Zephyr – and run `tools/hil/p02_test.py`, which sends `help`, `status`, `period`, `blink` and an unknown command over serial and checks the replies | GitHub's machines have no board. One runner per board so the boards are tested at the same time (a runner runs one job at a time). Its own user because a job runs whatever the workflow says; through `/mnt/c`, WSL also lets any Linux user start Windows programs as the Windows user. The whole image, because the board may have the other platform, a test build or (Nano) the Arduino bootloader on it. One run at a time, as each runner has one board. While a runner is offline its jobs wait in the queue (GitHub gives up after 24 hours); the other jobs are not affected. Rejected: one runner for all boards (would test them one after the other), the runner as your own user (a job could read your files). |
| Hardware test of both platforms on the Nano | Two jobs on the Nano's one runner: `hardware-test-nano` (ESP-IDF) and `hardware-test-nano-zephyr` (MCUboot at 0x0 and P02 at 0x20000 with esptool), each with its own concurrency group; the ESP-IDF job erases its `nvs` partition (0x9000, 24 KB) before flashing | The runner runs one job at a time, so the jobs take turns and each starts by flashing its own platform. Zephyr's MCUboot (~37 KB from 0x0, see [Measurements](report/material.md#measurements)) covers the start of ESP-IDF's `nvs`; Zephyr's own `storage_partition` (0x3B0000) is outside ESP-IDF's image. Rejected: one concurrency group for both jobs (a group keeps only one waiting job, so it would cancel one of them), a second runner for the same board (would only wait for the first), one job testing both platforms (one check for two results). Verified: both jobs passed in CI, the Zephyr job with MCUboot and P02, Nano (see [Verification](report/material.md#verification)). |
| Time limits for the hardware tests | `timeout-minutes: 10` on the hardware jobs; `tools/hil/p02_test.py` writes with a 2 s timeout | A board that took no input made the test's `write()` block, and the job held the Nano's runner until GitHub cancelled it after 6 hours. Verified: with a build that takes no input, the test fails after 2 s, `arduino_nano_esp32/esp32s3/procpu` (see [Verification](report/material.md#verification)). |
| Runner online only with its board | `tools/hil/runner_guard/`: a systemd timer (root) every 30 s starts a runner's service when its port is there, and stops it when the port has been gone for 2 minutes and no job runs (no `Runner.Worker` from the runner's folder); ports, folders and service names in `/etc/p02-runner-guard.conf` | A runner without its board took jobs and failed them; the Nano has a runner at home and at work. A stopped runner is offline, so its jobs wait for one with the board. The 2 minutes and the job check: a board leaves USB for a moment each time a job flashes it, and stopping the runner cancels its job. Root, so a job cannot turn the guard off; for the same reason the service names are in the guard's file, not read from the runner's `.service`. Rejected: `BindsTo=` the port's device unit (stops the runner in the middle of its job when the board resets); a check only in the job (the job still lands on the PC without the board); the service name from the runner's `.service` (owned by `ghrunner` in a folder owned by `ghrunner`, so a job could make root start or stop any service). Verified: start (Nucleo) and stop after 2 minutes (Daisy), and the job check matches a running job (Nano), QR-PF2KTLE6 (see [Verification](report/material.md#verification)); not yet tested: a port gone for 2 minutes during a job. |
| Using a board that has a runner | `tools/hil/runner_pause.sh <board>… -- <command>` (`nano`, `daisy`, `nucleo`, from the folders in `/etc/p02-runner-guard.conf`; a board without a runner on this PC is skipped), and `tools/hil/runner_tio.sh <board>` on top of it for `tio`: writes its PID to `/run/p02-runner-guard/<runner folder>.paused`, waits until no `Runner.Worker` runs from the runner's folder, stops the runner's service, runs the command, and on exit removes the file and starts the service again; the guard skips a runner whose pause file holds a live PID, and removes a file whose PID is gone | A job on a board whose port your `tio` holds fails, and stopping a runner during a job cancels it. `runner_pause.sh` is split out of `runner_tio.sh` so that other programs, such as the firmware update demo app (two boards at once), pause the same way. Without the pause file the guard started the stopped runner again within 30 s, as the port was there. The PID, so a script killed without cleanup (terminal closed) does not leave the runner offline: the guard resumes it within 30 s. Cost: a job can still be taken between the last check and the stop, and is then cancelled. Rejected: stopping the runner without telling the guard (started again after 21 s). Verified: the runner stays offline while `tio` is open and comes back when it quits; with the old guard, started again after 21 s, Nucleo, QR-PF2KTLE6; `run.sh` pauses the Nucleo's and the Nano's runners and both come back when the app closes, QR-PF2KTLE6 (see [Verification](report/material.md#verification)); not yet tested: waiting for a running job, and the guard resuming after a killed script. |
| Attaching the boards to WSL | `tools/hil/p02-runners.ps1`, run at logon by a scheduled task: `usbipd attach --auto-attach` for each board, each in its own endless loop (also one keeping WSL running); the Nucleo and the Nano by USB ID (`--hardware-id 0483:374b`, `303a:1001`), the Daisy by bus ID with `--unplugged` | The boards leave USB at every reset, so they must be re-attached by themselves. The loops start an attach again after hibernation or a WSL restart, which are not a logon. By bus ID, a board moved to another USB port was no longer attached: the Nano moved from 3-3 to 2-3, and its jobs failed with `/dev/tty_arduino_nano_esp32 not found`. The Daisy stays on its bus ID, as it changes its USB ID in MCUboot's serial recovery and in DFU mode (`0483:df11`). Cost: two boards with the same USB ID on one PC would both match. `--unplugged` works only with `--busid`; with `--hardware-id`, the loop retries every 10 s instead. Rejected: bus IDs for all boards (a moved board is lost); the Daisy by USB ID (lost in recovery and DFU mode). Verified: all three attached, and each re-attached after `usbipd detach` (Nano by USB ID, Daisy by bus ID), QR-PF2KTLE6 (see [Verification](report/material.md#verification)); not yet tested: the script at logon. |
| Zephyr SDK in CI | `tools/zephyr_setup.sh` passes the job's token (`github.token`, as `GITHUB_TOKEN` on the four "Set up the Zephyr workspace" steps) to `west sdk install`; the four Zephyr jobs cache `~/zephyr-sdk-*` with `actions/cache`, key: the runner OS and a hash of `west.yml` and `tools/zephyr_setup.sh` | `west sdk install` fetches the SDK release list from GitHub's API. Without a token that is 60 requests per hour per IP address, shared with everyone on the hosted runner, and the Zephyr jobs failed with `403 API rate limit exceeded`; with the token it is 1,000 per hour for the repository. With the cache the script skips `west sdk install` (the toolchain is already in `$HOME/zephyr-sdk-*/gnu/`), so a hit makes no API request and downloads nothing; Zephyr finds the restored SDK in `$HOME` without its CMake package registration (`FindZephyr-sdk.cmake`). The key changes with the Zephyr version (and so the SDK version) and the toolchain list. On a miss the four jobs install in parallel: one saves the cache, the others print `Unable to reserve cache` (harmless). A branch uses its own caches and `main`'s. Without `GITHUB_TOKEN`, as on a PC, the script works as before. Rejected: a personal access token as a repository secret (`github.token` is enough and expires with the job); the cache alone (a miss still calls the API); leaving the SDK's host tools out in CI (`--no-hosttools`: a smaller cache, not needed for the fix). Verified: the token in use and no rate-limit message, the cache saved on a miss (544 MB), and restored on the next run: no `west sdk install` and no API request, the setup step ~30 s shorter, all four Zephyr jobs (see [Verification](report/material.md#verification)). |

---

## Daisy Seed (work in progress): P02 on the Daisy

The board definition is in `zephyr/boards/electrosmith/daisy_seed/`, with its own board document
(`doc/index.md`) and its own [`AGENTS.md`](zephyr/boards/electrosmith/daisy_seed/AGENTS.md): design decisions
about the board definition (targets, MCUboot, recovery mode, QSPI, USB), the bring-up and its lessons.
Read that file before changing anything in the board directory. P02 on the Daisy for people:
[docs/p02_daisy_seed.md](docs/p02_daisy_seed.md).

| Decision | Choice | Why |
|---|---|---|
| Where P02 runs | MCUboot in the 128 KB internal flash; P02 stored in the 8 MB QSPI flash | P02 is ~133 KB (signed image, see [Measurements](report/material.md#measurements)); the STM32H750 has 128 KB internal flash |
| RAM load, not XIP | P02 is built for `daisy_seed/stm32h750xx/ram_load` and uses ~153 KB of the 512 KB AXI SRAM (code, data and stack; see [Measurements](report/material.md#measurements)) | `store` writes NVS in QSPI, which a program running from QSPI cannot do. Rejected: XIP from QSPI (details in the board definition's `AGENTS.md`). |
| Main stack | `CONFIG_MAIN_STACK_SIZE=4096` in `zephyr/app/prj.conf` | Zephyr's default 1 KB overflowed on `store` (Settings → NVS → flash driver in the main thread); with the MPU stack guard the app halted. The Nano's board already used 4 KB, so it never showed there |
| App wiring | One overlay per board in `zephyr/app/boards/` providing `p02-led` and `zephyr,user`: `arduino_nano_esp32_procpu.overlay`, `daisy_seed_ram_load.overlay` | `factory::Zephyr` uses only those names; `boards/<board>.overlay` replaces `app.overlay`. See *App overlays* under Board and devicetree for the file name. |
| Wiring comments | Give all three names: Daisy name, physical pin, STM32 name (`/* D15 = pin 22 = PC0 */`) | Only the physical pin number matches the board's print; the STM32 name is what the datasheet and errors use |
| CI | A separate job per board: the Nano's `zephyr-build-nano` stays, a new Daisy job builds Zephyr's blinky on `daisy_seed` and P02 with MCUboot (`--sysbuild`) on `daisy_seed/stm32h750xx/ram_load` | Each job is its own check in the PR, so it shows directly whether Zephyr works for the Nano and/or the Daisy. Cost: the workspace setup runs in both jobs (in parallel) – runner time and energy, judged worth it. Later: per-board setup, so each job downloads only its own toolchain |
| Role mapping | External parts, like the Nano: `StatusLed` = LED on D26 = pin 33 = PD11 (330 Ω to GND, active high); `TempSensor` = potentiometer simulating a TMP36 on A3/D18 = pin 25 = PA7 (ADC1 ch 7), fed from 3V3 pin 38 / GND pin 40 | Pins 16, 20–24 are used by another project on the same breadboard. D1–D14 and D29–D30 are kept free for the Daisy's usual buses (SD card, SPI, I2C, UART, USB HS). Breadboard tip: on the side with pins 21–40, the row number counts the other way, so one row off is an easy mistake. Verified: pin 33 = D26 and pin 25 = A3, Daisy (see [Verification](report/material.md#verification)). |
| Modules | `hal_stm32`, `cmsis_6` (Cortex-M; `cmsis` is for Cortex-A/R), `mcuboot` and `zcbor` (MCUboot's serial recovery) in `west.yml`; `arm-zephyr-eabi` in `tools/zephyr_setup.sh` | Needed to build for the STM32H750 |

Open items: **P02 sometimes starts with its USB off** after a software reset (`smpmgr os reset`, the end of
`west flash`), never seen after power-on or RESET. P02 runs, but the PC sees no device on the port (UsbTreeView:
port empty). A probe on the board showed `usbd_init()` failing with `-EIO` (likely `HAL_PCD_Init`, the USB
core reset timing out) and a retry 1 s later failing too; RESET recovers. Not reproducible on demand (a few times
in an afternoon). Next step if it returns: save the USB/RCC/PWR registers in `__noinit` RAM on failure and print
them after RESET, and try a retry after an RCC reset of OTG FS. Seen with `board.c` in place; whether it also
happens without it is not yet known. Other open items: a `zephyr/module.yml` with `board_root: zephyr`, so builds find our boards without `-DBOARD_ROOT` (needed today even for `zephyr/app` with `--sysbuild`); P02 on `native_sim` (emulated LED, ADC and flash; its own branch); **the watchdog on the Daisy**
(`watchdog0` = IWDG, added with #77, not tested with P02 yet): check that `hang` restarts the board, and
whether `Last reset was caused by the watchdog` is printed – `mcuboot_hooks.c` clears the reset flags
(`RCC->RSR`) before P02 reads them, so `causedLastReset()` is expected to be false there.

Open items for firmware updates in the RAM-load variant: **what test, confirm and revert mean there** –
MCUboot copies an image into RAM instead of swapping slots, and the update demo
(f06ade1) says the Daisy's RAM load "has no rollback"; this decides whether both variants can
offer the same update flow. The **USB-off fault** above comes after a software reset, which ends every
update (`smpmgr os reset`): a Daisy that was just updated may run P02 without its USB, so the update looks
failed although it worked. **Locking MCUboot** (secure boot): the ROM bootloader (`dfu-util`, BOOT + RESET)
can rewrite the internal flash and so replace MCUboot; the option bytes (write protection, RDP level) can
stop that, but also block our own `dfu-util` flashing, and the highest RDP level cannot be undone. Check
ST's documentation for the STM32H750 before deciding.

---

## Nucleo-G0B1RE (work in progress): P02 on the Nucleo

The ST Nucleo-G0B1RE (STM32G0B1RE, Cortex-M0+, 512 KB flash, 144 KB RAM, on-board ST-Link/V2-1 `0483:374b`)
is in Zephyr (`deps/zephyr/boards/st/nucleo_g0b1re/`), so there is no board definition or board document
here. P02 on the Nucleo for people: [docs/p02_nucleo_g0b1re.md](docs/p02_nucleo_g0b1re.md).

| Decision | Choice | Why |
|---|---|---|
| Board definition | Zephyr's own `nucleo_g0b1re` | It already has a console (USART2 via the ST-Link), `watchdog0` = IWDG, `adc1` with PA0/PA1 and a 64 KB `storage_partition` |
| MCUboot | MCUboot (~26 KB) in the board's 48 KB `boot_partition`, P02 (~48 KB) linked to the 198 KB `slot0_partition` at 0xC000 (see [Measurements](report/material.md#measurements)) | The board's partitions are already laid out for MCUboot. P02 only fits since `std::cout` is gone (~206 KB before). Swap using offset (`zephyr/app/Kconfig.sysbuild`), 2 KB sectors, slot 1 one sector larger (see *Slot sizes for swap using offset*). Verified: the update demo, v2 one sector into slot 1 (0x0803E800) starts as a test and the next reset reverts to v1, Nucleo; before that with swap using move (v2 at 0x0803E000). |
| Flash runner | `--runner openocd` | OpenOCD comes with the Zephyr SDK. Rejected: STM32CubeProgrammer, the board's first runner (not installed). |
| Role mapping | `StatusLed` = external LED on D6 = PB14 (330 Ω to GND, active high); `TempSensor` = TMP36 on A0 = PA0 (ADC1 ch 0), Vs from 3V3 | D6 as on the Nano, so the wiring is the same. A0 because the board already has PA0 in `adc1`'s pinctrl. Rejected: the on-board LD4 (PA5 = D13), tried first. Verified: the LED on D6, and A0 over ~0–3300 mV, Nucleo (see [Verification](report/material.md#verification)). |
| udev | `0483:374b` → `/dev/tty_nucleo_g0b1re` (`-echo`), and `MODE=0660 GROUP=dialout` on the USB device | OpenOCD failed with `LIBUSB_ERROR_ACCESS` without it. The rule matches any ST-Link/V2-1 (most Nucleo-64 boards) |
| Watchdog | The board's `watchdog0` (IWDG), as on the other boards | MCUboot leaves the reset flags alone here (unlike the Daisy's `mcuboot_hooks.c`), so P02 can report the watchdog as the reset cause. Verified: `hang` restarts P02 through MCUboot and the reset cause is the watchdog, Nucleo (see [Verification](report/material.md#verification)). |
| CI hardware test | `zephyr-build-nucleo` builds on GitHub and uploads MCUboot's `zephyr.hex` and P02's `zephyr.signed.hex`; `hardware-test-nucleo` flashes both on a self-hosted runner (label `nucleo_g0b1re`) with OpenOCD from apt (`board/st_nucleo_g0.cfg`, the file Zephyr's board uses) and runs `tools/hil/p02_test.py` | The runner needs no Zephyr workspace or SDK, and flashes exactly what CI built. Rejected: building on the runner (needs the Zephyr workspace and SDK on the PC). Verified: the job passed in CI with MCUboot and P02, Nucleo (see [Verification](report/material.md#verification)). |

Open items: the wiring picture the user drew shows an MB1814C (USB-C, STLINK-V3), while
the board here reports an ST-Link/V2-1 – check which board revision it is.
