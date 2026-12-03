# Firmware update demo app: plan

A desktop app on the PC that shows firmware updates on the boards: pick a demo build, upload it, test
or install it, restart, and confirm or revert it, while the serial log shows what each board does.
The design decisions are in [AGENTS.md](../../../AGENTS.md) (*Firmware update demo app*); this file
says what is built in which order. Mockup: https://claude.ai/artifact/43NmPCdXVcXpwTaARvbb4A

Agreed 2026-12-01.

## Iteration 1: the update demo on the Nucleo and the Nano

Only the PC side; P02 is not changed.

* `tools/hil/runner_pause.sh` (its own pull request, `feature/runner-pause`): pauses the boards' CI
  runners while a command runs; `runner_tio.sh` uses it.
* `tools/fw_update_demo/run.sh`: starts the app with the Nucleo's and the Nano's runners paused.
* `tools/fw_update_demo/build_demo.sh` and `demo_builds.conf`: the demo builds, a list per board (unsigned
  in different confirm modes, and signed with the demo key or another key), all with a 20 s time limit
  for confirming. Added 2026-12-02.
* The app:
  * candidate firmware: the demo builds found in `zephyr/app/build/*/`, and *Add file…*
  * a card per board (Nucleo, Nano): the slots, read over SMP, each matched to its demo build
  * upload with progress, then *Test* or *Install permanently*, then *Restart*
  * while a test image runs: a countdown to the time limit, *Confirm as P02*, *Confirm as client*,
    *Revert as client*, *Hang*
  * the serial log of all boards, and a box for text commands
* Unit tests for the app's model, run in CI.

The first demo build is flashed by hand (`west flash`).

## Iteration 2: flashing

Only the PC side; P02 is not changed. Split from the self-test 2026-12-02, so flashing comes first.

* The app: *Flash* per board, for the demo build chosen: erases both slots, then writes MCUboot and
  P02, with the GUI's hold on the port let go meanwhile.

## Iteration 3: self-test

* P02: the self-test behaviour acts at boot (`pass` confirms, `fail` reverts), and a `revert` command.
  A branch of its own (#127, merged).
* The app: *Pass*, *Fail*, *Skip* (`selftest`, then `store`), and *Revert as P02*.

## Iteration 4: the rest

* The Daisy: a card with the serial log, text commands and `status`; its update buttons fail with the
  board's answer (no fuz on the Daisy).
* Log filters: per board, timer lines on or off.
* The time limit as a setting per demo build.
* fuz: `by_product` refuses the client's image state writes (a pull request in fuz). Until then
  *Confirm as client* is accepted in every confirm mode.
* Then the fuz app, with the SMP and port part moved to fuz.
* Later, a branch of its own: more in the version, or a protected TLV (part of the hash), so each
  variant has its own hash and the app can name the build in a slot exactly.
