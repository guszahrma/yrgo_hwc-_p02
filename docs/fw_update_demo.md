# Firmware update demo app

A desktop app that shows P02's firmware update on the Nucleo-G0B1RE and the Arduino Nano ESP32:
upload a new version, test it or install it for good, restart, and confirm or revert it, while the
serial log shows what each board does. The Daisy Seed is not in it yet (it has no firmware update).
*Copy selection* and *Copy whole log* under the log put it on the clipboard, e.g. for a bug report.

## Before you start

* The Zephyr workspace: `tools/zephyr_setup.sh` (see [Zephyr environment](platform_zephyr.md)). The app
  runs in the repository's `.venv`, which has `smpclient` and `esptool`.
* Tkinter for the window: `sudo apt install python3-tk`.
* OpenOCD for flashing the Nucleo: `sudo apt install openocd` (the app runs `openocd` from the `PATH`).
* The udev rules, for the fixed port names (`/dev/tty_nucleo_g0b1re`, `/dev/tty_arduino_nano_esp32`):
  see [fixed port names](setup.md#fixed-port-names).
* The boards attached to WSL (`usbipd attach`, see [Setup](setup.md)).

## 1. Build the demo builds

A *demo build* is P02 for one board with a chosen version, *confirm mode* (who may confirm a new
image: P02, the client – this app – or both) and signature (`none`, `demo_key` or `other_key`). All
of them have a 20 s time limit: if nobody confirms a test image within 20 s, the board restarts and
the previous version comes back.

```bash
tools/fw_update_demo/build_demo.sh all                # the list in demo_builds.conf, ~1–2 min each
tools/fw_update_demo/build_demo.sh nucleo 2.0.0 by_any  # or one at a time
tools/fw_update_demo/build_demo.sh nucleo 2.0.0 by_product demo_key
tools/fw_update_demo/build_demo.sh nucleo 1.0.0 by_product none boot_wdt
```

They land in `zephyr/app/build/<board>_v<version>_<mode>`, e.g. `nucleo_g0b1re_v2.0.0_by_any`, with
`_demo_key` or `_other_key` at the end for a signed one and `_boot_wdt` for one with MCUboot's
watchdog, where the app finds them. The app's *Signature* column shows how each image is signed.

Some demo builds give the same image hash, so a slot may name several (see [Known issues](#known-issues)).

A `boot_wdt` build (folder ending in `_boot_wdt`) has a bootloader that starts the board's watchdog
(10 s) before it starts the new image. Flash one first if you want an image that never gets as far as
P02 – one for the other board, for example – to be restarted and reverted by itself. Without it, such
an image hangs until you press RESET.

## 2. Start the app

```bash
tools/fw_update_demo/run.sh                  # both boards
tools/fw_update_demo/run.sh --boards nucleo  # one board
```

It asks for your `sudo` password: it takes the boards' CI runners offline while it runs, so no CI job
takes the ports, and brings them back when you close it.

## 3. Flash the first one

Choose a v1 demo build under *Demo build* on the board's card and press *Flash MCUboot and P02*. The
app lets go of the port, erases both slots (so that no old version comes back), writes the demo
build's bootloader (MCUboot) and P02, and connects again; the log shows each step. Stored settings
are kept. The card's *Bootloader* line then names the build it came from.

Without the app, with the Zephyr environment set up:

```bash
west flash -d zephyr/app/build/nucleo_g0b1re_v1.0.0_by_product --runner openocd
west flash -d zephyr/app/build/arduino_nano_esp32_v1.0.0_by_product --esp-device /dev/tty_arduino_nano_esp32
```

`west flash` does not erase the slots: if the board has been used for an update before, erase them
first (see the update demo in [platform_zephyr.md](platform_zephyr.md)), or an old version may come back.

## 4. Show an update

1. Choose a demo build under *Demo build* and press *Upload to slot 1*. The list shows the board's
   own builds; untick *Only this board's* to also upload a build for the other board.
2. Choose what P02's self-test does after the update: *Pass* (P02 confirms), *Fail* (P02 reverts)
   or *Skip* (P02 decides nothing; you decide after the restart). The card shows it under *Self-test
   behaviour*; it is stored, so it also holds after a reset.
3. Choose what P02 does when the app asks it to restart: *Auto-confirm* (P02 shuts down and lets
   the restart go ahead at once, the default) or *User-confirm* (P02 waits for you). The card shows
   it under *Restart request*; it is stored too.
4. Press *Test* (one boot as a test) or *Install permanently* (no test, no self-test).
5. Press *Restart*. With *User-confirm*, P02 prints `Restart requested: …`: press *Ready for
   restart* within 1.5 s. Without it, the board answers *busy* (`rc 10: busy` in the log), nothing
   restarts, and you can press *Restart* again. The new version starts; as a test, the card counts
   down the time limit, and with *Pass* or *Fail* the self-test decides after 5 s.
6. With *Skip*, or within the 5 s, decide:
   * *Confirm as P02* – P02's `confirm` command: P02 keeps the new version.
   * *Revert as P02* – P02's `revert` command: P02 restarts, and the previous version comes back.
   * *Confirm as client* – the app confirms over SMP.
   * *Revert as client* – the app restarts the board without confirming: the previous version comes
     back. With *User-confirm*, press *Ready for restart* here too.
   * *Hang* – P02 stops working; the watchdog restarts the board and the previous version comes back.
   * Nothing – after 20 s the board restarts and the previous version comes back.

Every button is always there: if the confirm mode does not allow something, the board says so in the
log. For example, with a `by_client` demo build P02's own `confirm` is refused. Known limit: in
`by_product`, *Confirm as client* is still accepted, until the firmware update module refuses it.

To start over, upload and install v1 the same way.

## 5. Show signed images

Flash a `demo_key` v1 (step 3, e.g. `nucleo_g0b1re_v1.0.0_by_product_demo_key`): its bootloader
(MCUboot) starts only images signed with the demo key. Then upload, *Test* and *Restart*:

* a `demo_key` v2 starts as a test, as before;
* an unsigned v2 (no `_demo_key` in the name) or an `other_key` v2 does not start: the bootloader
  finds the signature missing or wrong, and v1 keeps running.

The demo key is MCUboot's own test key, which anyone can download: it shows how signing works, not
how to protect a product. A board with an unsigned demo build's bootloader starts every image,
signed or not.

## Known issues

* **Some demo builds give the same image hash, so the app cannot tell which one is on the board.**
  The board reports only the hash. It covers the header and the code, not the signature, so a signed
  and an unsigned build share it; `by_any` and `by_product` even give the same bytes while the
  firmware update module treats them alike. A slot then names all
  the builds that fit, and the *Bootloader* line may say *unknown*. To be solved so that each variant
  gives its own hash:
  * `by_any` and `by_product` differ once the firmware update module refuses the client's confirm in
    `by_product`;
  * a signed and an unsigned build differ only if the version, or extra information in the image
    (a protected TLV, part of the hash), tells them apart.
