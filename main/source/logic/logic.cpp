/**
 * @file Implementation of the Logic class for handling commands and controlling the LED and other
 * components.
 */
#include <charconv>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <string_view>
#include <thread>

#include "logic/logic.h"

namespace logic
{
// All output goes through the serial driver, not std::cout: <iostream> costs ~160 KB of flash on
// Zephyr (streams and locales). Lines with numbers are formatted with std::snprintf first.

// --------------------------------------------------------------------------------
Logic::Logic(driver::factory::Interface& factory) noexcept
    : myPeriodLengthMs{DefaultPeriodMs} // Until loadStoredUserSettings() reads the stored one
    , myBlinkState{false}               // Initialize blink state to off
    , myHung{false}                     // Kick the watchdog until 'hang'
    , myRestarting{false}               // Until a restart for a firmware update goes ahead
    , mySelfTestBehaviour{SelfTestBehaviour::Skip}      // Until the stored one is loaded
    , myRestartBehaviour{RestartBehaviour::AutoConfirm} // Until the stored one is loaded
    , myRestartWaiting{false}                           // Until a restart request waits for 'ready'
    , mySelfTestRunning{false}                          // Until startSelfTest() starts it
    , myBoard{factory.board()}
    , myBoardTarget{factory.boardTarget()}
    , myPlatform{factory.platform()}
{
    // Create the drivers for this platform, then load the stored user settings.
    mySerialDriver = factory.createSerial();
    myStatusLed =
        factory.createGpio(driver::factory::GpioId::StatusLed, driver::gpio::Direction::OUTPUT);
    myTempSensorAdc =
        factory.createAdc(driver::factory::AdcId::TempSensor, TempSensorReferenceVoltage);
    myTempSensor  = factory.createTempSensor(*myTempSensorAdc);
    myTimerDriver = factory.createTimer();
    myTimerDriver->stop(); // Blinking is off until 'blink on' or the stored settings start it
    mySelfTestTimer = factory.createTimer();
    mySelfTestTimer->stop(); // Started only if the image is being tested (startSelfTest())
    mySelfTestTimer->setPeriod(SelfTestDurationMs);
    myNvsUserSettingsStorage = factory.createNvs("user_settings");
    myWatchdog               = factory.createWatchdog(driver::factory::WatchdogTimeoutMs);
    myBoot                   = factory.createBoot();

    if (myWatchdog->causedLastReset())
    {
        mySerialDriver->print("Last reset was caused by the watchdog\r\n");
    }

    loadStoredUserSettings();
    startSelfTest();
}

// --------------------------------------------------------------------------------
Logic::~Logic() noexcept
{
    // Stop blinking. The drivers themselves are destroyed automatically afterwards, in reverse
    // order of declaration, so the temperature sensor goes before the ADC it refers to.
    myTimerDriver->stop();
}

// --------------------------------------------------------------------------------
void Logic::run() noexcept
{
    mySerialDriver->print(
        "write relevant command, write help to get a list of available commands\r\n");

    // The main loop: one pass at a time, forever. Tests call step() directly instead, so that they
    // get control back after each pass.
    while (true)
    {
        step();
    }
}

// --------------------------------------------------------------------------------
void Logic::step() noexcept
{
    // Must be at least one FreeRTOS tick (10 ms with CONFIG_FREERTOS_HZ=100): shorter sleeps
    // busy-wait in ESP-IDF, so the idle task never runs and the task watchdog fires
    constexpr std::uint8_t sleepDuration_ms{10};

    char buffer[InputLineSize]{};

    // Tell the watchdog that the loop is still running. After 'hang' (see handleHang()) the
    // kicks stop, and the watchdog restarts the system as if the loop had hung.
    if (!myHung) { myWatchdog->kick(); }

    // A restart for a firmware update: shut down once per request (at once, or after 'ready' with
    // user-confirm), then wait for it
    if (myRestarting) { waitForRestart(); }
    else
    {
        checkRestartRequest();
    }

    // Handle a command if a whole line has arrived; otherwise sleep briefly so the loop does not
    // busy-wait.
    if (mySerialDriver->readLine(buffer, sizeof(buffer)))
    {
        mySerialDriver->print("\r\n\r\nReading line...");
        mySerialDriver->print(buffer);
        mySerialDriver->print("\r\n");

        // The restart may come at any moment: a command such as 'store' could be cut off
        if (myRestarting)
        {
            mySerialDriver->print("Preparing for restart: command rejected\r\n");
            return;
        }

        std::string_view input{buffer, std::strlen(buffer)};

        // Split into first word and the rest
        auto spacePos = input.find(' ');
        auto cmd      = input.substr(0, spacePos);
        auto args =
            (spacePos != std::string_view::npos) ? input.substr(spacePos + 1) : std::string_view{};
        if ("help" == cmd || "Help" == cmd)
            handleHelp();
        else if (cmd == "on")
            handleOn();
        else if (cmd == "off")
            handleOff();
        else if (cmd == "status")
            handleStatus();
        else if (cmd == "hang")
            handleHang();
        else if (cmd == "blink")
        {
            if (args == "on")
                handleBlinkOn();
            else if (args == "off")
                handleBlinkOff();
            else
                mySerialDriver->print("Usage: blink on | blink off\r\n");
        }
        else if (cmd == "period")
        {
            std::uint16_t ms{};

            // Parse the argument as a number. std::from_chars returns where it stopped (ptr) and an
            // error code (ec), unpacked with a structured binding. ec is set if args is empty, not
            // a number or too large for std::uint16_t.
            const auto [ptr, ec] = std::from_chars(args.data(), args.data() + args.size(), ms);

            // ptr must reach the end of args, so "500abc" is not accepted as 500.
            if ((std::errc{} == ec) && (args.data() + args.size() == ptr))
                handlePeriod(ms);
            else
                mySerialDriver->print("Usage: period <ms>, e.g. period 500\r\n");
        }
        else if (cmd == "store")
            handleStore();
        else if (cmd == "confirm")
            handleConfirm();
        else if (cmd == "revert")
            handleRevert();
        else if (cmd == "selftestmode")
            handleSelfTestMode(args);
        else if (cmd == "restartmode")
            handleRestartMode(args);
        else if (cmd == "ready")
            handleReady();
        else
            handleUnknownCommand(cmd);
    }
    else
    {
        std::this_thread::sleep_for(std::chrono::milliseconds(sleepDuration_ms));
    }

    // The simulated self-test gives its result once its time has passed. Not after 'hang': a hung
    // program must not confirm, the watchdog's restart reverts instead. Not while waiting for a
    // restart either: shutDown() has stopped it.
    if (!myHung && mySelfTestRunning && mySelfTestTimer->timeout()) { finishSelfTest(); }

    // Blinking: toggle the LED each time the blink period has elapsed. timeout() is only true while
    // the timer is running, i.e. after 'blink on'.
    if (myTimerDriver->timeout())
    {
        myStatusLed->toggle();
        myTimerDriver->start(); // Restart the timer for the next period
    }
}

// --------------------------------------------------------------------------------
void Logic::handleHelp() noexcept
{
    mySerialDriver->print("\r\nHandling 'Help' command...\r\n"
                          "\r\nAvailable commands:\r\n"
                          "  on\r\n"
                          "  off\r\n"
                          "  blink on\r\n"
                          "  blink off\r\n"
                          "  period <ms>\r\n"
                          "  status\r\n"
                          "  store\r\n");

    // Only the commands that work on this board
    if (myBoot->isUpdateSupported())
    {
        mySerialDriver->print(
            "  confirm  (keeps the running firmware after an update)\r\n"
            "  revert  (goes back to the previous firmware while a new one is "
            "being tested)\r\n"
            "  selftestmode pass|fail|skip  (demo: how the self-test after the next "
            "update behaves; save with 'store')\r\n"
            "  restartmode auto-confirm|user-confirm  (demo: whether a restart request "
            "is confirmed at once or waits for 'ready'; save with 'store')\r\n"
            "  ready  (confirms a waiting restart request: shuts down and lets the "
            "restart go ahead)\r\n");
    }
    mySerialDriver->print("  hang  (tests the watchdog: the board restarts after a few seconds)\r\n"
                          "  help\r\n");
}

// --------------------------------------------------------------------------------
void Logic::handleUnknownCommand(const std::string_view& cmd) noexcept
{
    // A string_view is not null-terminated: %.*s prints exactly cmd.size() characters.
    char line[OutputLineSize]{};
    std::snprintf(line, sizeof(line), "\r\nHandling unknown command: %.*s\r\n",
                  static_cast<int>(cmd.size()), cmd.data());
    mySerialDriver->print(line);
    mySerialDriver->print("Type 'help' to see the list of available commands.\r\n");
}

// --------------------------------------------------------------------------------
void Logic::handleOn() noexcept
{
    mySerialDriver->print("\r\nHandling 'on' command...\r\n");

    myStatusLed->write(true);
}

// --------------------------------------------------------------------------------
void Logic::handleOff() noexcept
{
    mySerialDriver->print("\r\nHandling 'off' command...\r\n");

    myStatusLed->write(false);
}

// --------------------------------------------------------------------------------
void Logic::handleBlinkOn() noexcept
{
    mySerialDriver->print("\r\nHandling 'blink on' command...\r\n");

    myTimerDriver->start(); // Start the timer for blinking
    myBlinkState = true;
}

// --------------------------------------------------------------------------------
void Logic::handleBlinkOff() noexcept
{
    mySerialDriver->print("\r\nHandling 'blink off' command...\r\n");

    myTimerDriver->stop(); // Stop the timer for blinking
    myBlinkState = 0;
}

// --------------------------------------------------------------------------------
void Logic::handlePeriod(uint16_t periodLengthMs) noexcept
{
    char line[OutputLineSize]{};
    std::snprintf(line, sizeof(line), "\r\nHandling 'period' command...%u ms\r\n",
                  static_cast<unsigned>(periodLengthMs));
    mySerialDriver->print(line);

    if ((MinPeriodMs > periodLengthMs) || (MaxPeriodMs < periodLengthMs))
    {
        std::snprintf(line, sizeof(line), "Invalid period (valid: %u-%u ms), keeping %u ms\r\n",
                      static_cast<unsigned>(MinPeriodMs), static_cast<unsigned>(MaxPeriodMs),
                      static_cast<unsigned>(myPeriodLengthMs));
        mySerialDriver->print(line);
        return;
    }

    myTimerDriver->setPeriod(periodLengthMs);
    myPeriodLengthMs = periodLengthMs; // Store the new period length
}

// --------------------------------------------------------------------------------
void Logic::handleStatus() noexcept
{
    mySerialDriver->print("Status:\r\n");
    mySerialDriver->print("Board: ");
    mySerialDriver->print(myBoard);
    mySerialDriver->print("\r\n");
    mySerialDriver->print("Board target: ");
    mySerialDriver->print(myBoardTarget);
    mySerialDriver->print("\r\n");
    mySerialDriver->print("Platform: ");
    mySerialDriver->print(myPlatform);
    mySerialDriver->print("\r\n");

    // The firmware: the running image and, with firmware update, the image in the second slot (a
    // new image to install, or the previous one after an update) and the demo self-test
    mySerialDriver->print("Firmware: ");
    printVersion(myBoot->version());
    if (!myBoot->isUpdateSupported())
    {
        mySerialDriver->print("\r\nFirmware update: not supported\r\n");
    }
    else
    {
        mySerialDriver->print(myBoot->isConfirmed()
                                  ? " (confirmed)\r\n"
                                  : " (not confirmed: type 'confirm' to keep it, or reset to go "
                                    "back)\r\n");

        // Without an image in the second slot there is nothing to swap in, so no test mark
        driver::boot::Version secondary{};
        if (myBoot->secondaryVersion(secondary))
        {
            mySerialDriver->print("Second slot: ");
            printVersion(secondary);
            mySerialDriver->print(myBoot->isSecondaryPending() ? " (test at next reset)\r\n"
                                                               : "\r\n");
        }
        else
        {
            mySerialDriver->print("Second slot: empty\r\n");
        }
        printSelfTestBehaviour();
        printRestartBehaviour();
    }
    mySerialDriver->print("Blink State: ");
    mySerialDriver->print(myBlinkState ? "on\r\n" : "off\r\n");
    mySerialDriver->print("Blink Period: ");
    mySerialDriver->print(std::to_string(myPeriodLengthMs).c_str());
    mySerialDriver->print(" ms\r\n");
    mySerialDriver->print("Current Temperature: ");
    mySerialDriver->print(std::to_string(myTempSensor->read()).c_str());
    mySerialDriver->print(" °C\r\n");
}

// --------------------------------------------------------------------------------
void Logic::handleStore() noexcept
{
    mySerialDriver->print("\r\nHandling 'store' command...\r\n");

    myNvsUserSettingsStorage->setString("blink_state", myBlinkState ? "on" : "off");
    myNvsUserSettingsStorage->setString("blink_period", std::to_string(myPeriodLengthMs));
    myNvsUserSettingsStorage->setString("selftestmode", selfTestName(mySelfTestBehaviour));
    myNvsUserSettingsStorage->setString("restartmode", restartName(myRestartBehaviour));

    mySerialDriver->print("Storing current state to non-volatile memory...\r\n");
}

// --------------------------------------------------------------------------------
void Logic::handleHang() noexcept
{
    mySerialDriver->print("\r\nHandling 'hang' command...\r\n");
    mySerialDriver->print(
        "Simulating a hung program: the watchdog is no longer kicked and restarts "
        "the system in a few seconds\r\n");

    // Stop kicking the watchdog, as a hung program would. The flag rather than an endless loop
    // here: the rest of the program keeps running until the restart, so 'hang' can also be tested
    // on the host.
    myHung = true;
}

// --------------------------------------------------------------------------------
void Logic::handleConfirm() noexcept
{
    mySerialDriver->print("\r\nHandling 'confirm' command...\r\n");

    if (!myBoot->isUpdateSupported())
    {
        mySerialDriver->print("Firmware update not supported on this board\r\n");
        return;
    }

    const driver::boot::ConfirmResult result{myBoot->confirm()};

    // Decided by hand: the simulated self-test has nothing left to decide
    if (mySelfTestRunning && myBoot->isConfirmed()) { stopSelfTest(); }
    printConfirmResult(result);
}

// --------------------------------------------------------------------------------
void Logic::printConfirmResult(const driver::boot::ConfirmResult result) noexcept
{
    switch (result)
    {
        case driver::boot::ConfirmResult::Confirmed:
            mySerialDriver->print("Firmware ");
            printVersion(myBoot->version());
            mySerialDriver->print(" confirmed: kept after the next reset\r\n");
            break;
        case driver::boot::ConfirmResult::AlreadyConfirmed:
            mySerialDriver->print("Firmware ");
            printVersion(myBoot->version());
            mySerialDriver->print(" is already confirmed\r\n");
            break;
        case driver::boot::ConfirmResult::NotAllowed:
            mySerialDriver->print(
                "Confirm not allowed: only the client confirms on this board (smpmgr image "
                "confirm)\r\n");
            break;
        case driver::boot::ConfirmResult::Failed:
            mySerialDriver->print("Confirm failed: ");
            printVersion(myBoot->version());
            mySerialDriver->print(
                " is still being tested, the previous version comes back at the next reset\r\n");
            break;
    }
}

// --------------------------------------------------------------------------------
void Logic::handleRevert() noexcept
{
    mySerialDriver->print("\r\nHandling 'revert' command...\r\n");

    if (!myBoot->isUpdateSupported())
    {
        mySerialDriver->print("Firmware update not supported on this board\r\n");
        return;
    }
    if (myBoot->isConfirmed())
    {
        mySerialDriver->print("Firmware ");
        printVersion(myBoot->version());
        mySerialDriver->print(" is confirmed: nothing to go back to\r\n");
        return;
    }
    revertToPrevious("Reverting: restarting, the previous version comes back\r\n");
}

// --------------------------------------------------------------------------------
void Logic::startSelfTest() noexcept
{
    // Only an image started as a test after an update is tested
    if (!myBoot->isUpdateSupported() || myBoot->isConfirmed()) { return; }

    if (SelfTestBehaviour::Skip == mySelfTestBehaviour)
    {
        mySerialDriver->print("Self-test skipped: confirm or revert by hand, or the next reset "
                              "reverts\r\n");
        return;
    }

    char line[OutputLineSize]{};
    std::snprintf(line, sizeof(line), "Self-test running (simulated): %s in %u s\r\n",
                  (SelfTestBehaviour::Pass == mySelfTestBehaviour) ? "passes" : "fails",
                  static_cast<unsigned>(SelfTestDurationMs / 1000U));
    mySerialDriver->print(line);
    mySelfTestRunning = true;
    mySelfTestTimer->start();
}

// --------------------------------------------------------------------------------
void Logic::finishSelfTest() noexcept
{
    stopSelfTest();

    // Confirmed meanwhile, e.g. by the client over SMP: already decided
    if (myBoot->isConfirmed())
    {
        mySerialDriver->print("\r\nSelf-test stopped: the firmware is already confirmed\r\n");
        return;
    }

    if (SelfTestBehaviour::Pass == mySelfTestBehaviour)
    {
        const driver::boot::ConfirmResult result{myBoot->confirm()};

        // Where only the client may confirm, waiting for it is the expected outcome, not an error
        if (driver::boot::ConfirmResult::NotAllowed == result)
        {
            mySerialDriver->print(
                "\r\nSelf-test passed (simulated): only the client may confirm on "
                "this board, waiting for it\r\n");
            return;
        }
        mySerialDriver->print("\r\nSelf-test passed (simulated)\r\n");
        printConfirmResult(result);
    }
    else
    {
        revertToPrevious("\r\nSelf-test failed: restarting, the previous version comes back\r\n");
    }
}

// --------------------------------------------------------------------------------
void Logic::stopSelfTest() noexcept
{
    mySelfTestRunning = false;
    mySelfTestTimer->stop();
}

// --------------------------------------------------------------------------------
void Logic::revertToPrevious(const char* const line) noexcept
{
    // The line first: the restart comes before the main loop could print anything more
    mySerialDriver->print(line);
    shutDown();

    // Returns only if the image was not reverted (on the board; the stub returns either way)
    if (!myBoot->revert())
    {
        mySerialDriver->print("Revert not possible: the previous version cannot be started, "
                              "continuing with the stored settings\r\n");
        loadStoredUserSettings();
    }
}

// --------------------------------------------------------------------------------
void Logic::handleSelfTestMode(const std::string_view& args) noexcept
{
    mySerialDriver->print("\r\nHandling 'selftestmode' command...\r\n");

    if (!myBoot->isUpdateSupported())
    {
        mySerialDriver->print("Firmware update not supported on this board\r\n");
        return;
    }

    if (args == "pass")
    {
        mySelfTestBehaviour = SelfTestBehaviour::Pass;
        mySerialDriver->print(
            "After the next update, the self-test will pass (demo): the update is kept.");
    }
    else if (args == "fail")
    {
        mySelfTestBehaviour = SelfTestBehaviour::Fail;
        mySerialDriver->print("After the next update, the self-test will fail (demo): the "
                              "previous version comes back.");
    }
    else if (args == "skip")
    {
        mySelfTestBehaviour = SelfTestBehaviour::Skip;
        mySerialDriver->print("After the next update, the self-test will not report (demo): "
                              "confirm or revert by hand, or the next reset reverts.");
    }
    else
    {
        mySerialDriver->print("Usage: selftestmode pass|fail|skip\r\n");
        return;
    }
    mySerialDriver->print(" Save with 'store' to keep it after a reset\r\n");
}

// --------------------------------------------------------------------------------
void Logic::handleRestartMode(const std::string_view& args) noexcept
{
    mySerialDriver->print("\r\nHandling 'restartmode' command...\r\n");

    if (!myBoot->isUpdateSupported())
    {
        mySerialDriver->print("Firmware update not supported on this board\r\n");
        return;
    }

    if (args == "auto-confirm")
    {
        myRestartBehaviour = RestartBehaviour::AutoConfirm;
        mySerialDriver->print("A restart request is confirmed at once (demo): P02 shuts down and "
                              "the restart goes ahead.");
    }
    else if (args == "user-confirm")
    {
        myRestartBehaviour = RestartBehaviour::UserConfirm;
        mySerialDriver->print("A restart request waits for 'ready' (demo): without it in time, the "
                              "client is answered busy and there is no restart.");
    }
    else
    {
        mySerialDriver->print("Usage: restartmode auto-confirm|user-confirm\r\n");
        return;
    }
    mySerialDriver->print(" Save with 'store' to keep it after a reset\r\n");
}

// --------------------------------------------------------------------------------
void Logic::handleReady() noexcept
{
    mySerialDriver->print("\r\nHandling 'ready' command...\r\n");

    if (!myBoot->isUpdateSupported())
    {
        mySerialDriver->print("Firmware update not supported on this board\r\n");
        return;
    }

    // Also when the request has just timed out: the client has been answered busy
    if (!myBoot->isRestartRequested())
    {
        mySerialDriver->print("No restart requested: nothing to confirm\r\n");
        return;
    }
    prepareForRestart();
}

// --------------------------------------------------------------------------------
void Logic::printVersion(const driver::boot::Version& version) noexcept
{
    char text[OutputLineSize]{};
    std::snprintf(text, sizeof(text), "v%u.%u.%u+%u", static_cast<unsigned>(version.major),
                  static_cast<unsigned>(version.minor), static_cast<unsigned>(version.revision),
                  static_cast<unsigned>(version.build));
    mySerialDriver->print(text);
}

// --------------------------------------------------------------------------------
void Logic::printSelfTestBehaviour() noexcept
{
    mySerialDriver->print("Self-test behaviour after next update: ");
    mySerialDriver->print(selfTestName(mySelfTestBehaviour));
    mySerialDriver->print(SelfTestBehaviour::Skip == mySelfTestBehaviour
                              ? " (demo: confirm or revert by hand, or the next reset reverts)\r\n"
                              : " (demo)\r\n");
}

// --------------------------------------------------------------------------------
void Logic::printRestartBehaviour() noexcept
{
    mySerialDriver->print("Restart request behaviour: ");
    mySerialDriver->print(restartName(myRestartBehaviour));
    mySerialDriver->print(RestartBehaviour::UserConfirm == myRestartBehaviour
                              ? " (demo: type 'ready' when a restart is requested)\r\n"
                              : " (demo)\r\n");
}

// --------------------------------------------------------------------------------
const char* Logic::restartName(const RestartBehaviour behaviour) noexcept
{
    switch (behaviour)
    {
        case RestartBehaviour::UserConfirm:
            return "user-confirm";
        case RestartBehaviour::AutoConfirm:
            break;
    }
    return "auto-confirm";
}

// --------------------------------------------------------------------------------
const char* Logic::selfTestName(const SelfTestBehaviour behaviour) noexcept
{
    switch (behaviour)
    {
        case SelfTestBehaviour::Pass:
            return "pass";
        case SelfTestBehaviour::Fail:
            return "fail";
        case SelfTestBehaviour::Skip:
            break;
    }
    return "skip";
}

// --------------------------------------------------------------------------------
void Logic::loadStoredUserSettings() noexcept
{
    mySerialDriver->print("\r\nLoading stored user settings...\r\n");

    std::string blinkState;
    std::string blinkPeriod;
    std::string selfTest;
    std::string restart;

    if (!(myNvsUserSettingsStorage->getString("blink_state", blinkState)))
        blinkState = "off"; // Default to "off" if not found
    if (!(myNvsUserSettingsStorage->getString("blink_period", blinkPeriod)))
        blinkPeriod = std::to_string(DefaultPeriodMs); // Default if not found

    myBlinkState = (blinkState == "on");

    // Missing or unknown gives skip: an update is not kept unless someone chooses it
    if (!(myNvsUserSettingsStorage->getString("selftestmode", selfTest))) { selfTest = "skip"; }
    mySelfTestBehaviour = ("pass" == selfTest)   ? SelfTestBehaviour::Pass
                          : ("fail" == selfTest) ? SelfTestBehaviour::Fail
                                                 : SelfTestBehaviour::Skip;

    // Missing or unknown gives auto-confirm: a restart request goes ahead, as without the setting
    if (!(myNvsUserSettingsStorage->getString("restartmode", restart)))
    {
        restart = "auto-confirm";
    }
    myRestartBehaviour =
        ("user-confirm" == restart) ? RestartBehaviour::UserConfirm : RestartBehaviour::AutoConfirm;

    // Parse the stored period without exceptions (std::stoi throws on bad data, and this function
    // is noexcept) and without silent wrap-around (a cast to uint16_t turns 70000 into 4464).
    std::uint32_t parsed{};
    const auto [ptr, ec] =
        std::from_chars(blinkPeriod.data(), blinkPeriod.data() + blinkPeriod.size(), parsed);

    // Valid only if it is a number, the whole string was read and it is in the range that `period`
    // accepts (old or corrupt data in NVS falls back to the default)
    const bool valid{(std::errc{} == ec) && (blinkPeriod.data() + blinkPeriod.size() == ptr) &&
                     (MinPeriodMs <= parsed) && (MaxPeriodMs >= parsed)};

    if (valid) { myPeriodLengthMs = static_cast<std::uint16_t>(parsed); }
    else
    {
        char line[OutputLineSize]{};
        std::snprintf(line, sizeof(line), "Invalid stored blink period '%s', using %u ms\r\n",
                      blinkPeriod.c_str(), static_cast<unsigned>(DefaultPeriodMs));
        mySerialDriver->print(line);
        myPeriodLengthMs = DefaultPeriodMs;
    }

    mySerialDriver->print("Loaded user settings:\r\n");
    mySerialDriver->print("Blink State: ");
    mySerialDriver->print(myBlinkState ? "on\r\n" : "off\r\n");
    mySerialDriver->print("Blink Period: ");
    mySerialDriver->print(std::to_string(myPeriodLengthMs).c_str());
    mySerialDriver->print(" ms\r\n");
    if (myBoot->isUpdateSupported())
    {
        printSelfTestBehaviour();
        printRestartBehaviour();
    }

    myTimerDriver->setPeriod(myPeriodLengthMs);
    if (myBlinkState)
        myTimerDriver->start(); // Start the timer for blinking if it was previously on
}

// --------------------------------------------------------------------------------
void Logic::checkRestartRequest() noexcept
{
    if (!myBoot->isRestartRequested())
    {
        // A request that waited for 'ready' and timed out: the client has been answered busy
        if (myRestartWaiting)
        {
            myRestartWaiting = false;
            mySerialDriver->print("\r\nRestart request not confirmed in time: declined, firmware "
                                  "not changed\r\n");
        }
        return;
    }

    if (RestartBehaviour::AutoConfirm == myRestartBehaviour) { prepareForRestart(); }
    else if (!myRestartWaiting)
    {
        // Once per request; P02 runs on as before until 'ready'
        myRestartWaiting = true;
        printRestartPurpose("\r\nRestart requested: ");
        mySerialDriver->print("Type 'ready' to shut down and let it go ahead\r\n");
    }
}

// --------------------------------------------------------------------------------
void Logic::printRestartPurpose(const char* const lead) noexcept
{
    // What the restart is meant to do; the outcome is not known yet
    mySerialDriver->print(lead);
    driver::boot::Version secondary{};
    if (myBoot->isSecondaryPending() && myBoot->secondaryVersion(secondary))
    {
        printVersion(secondary);
        mySerialDriver->print(" will be started as a test\r\n");
    }
    else
    {
        mySerialDriver->print("firmware not changed\r\n");
    }
}

// --------------------------------------------------------------------------------
void Logic::prepareForRestart() noexcept
{
    myRestartWaiting = false; // Decided: also when the behaviour changed while it waited
    printRestartPurpose("\r\nPreparing for restart: ");
    shutDown();
    mySerialDriver->print("Ready for restart\r\n");

    if (myBoot->setReadyForRestart())
    {
        // Keep the loop running one more pass, so the reply to the restart request is sent
        myRestarting = true;
    }
    else
    {
        // The client has already been answered busy: continue as after a reset
        mySerialDriver->print("Restart declined (too late): firmware not changed, continuing with "
                              "the stored settings\r\n");
        loadStoredUserSettings();
        startSelfTest(); // shutDown() stopped it; the image is still being tested
    }
}

// --------------------------------------------------------------------------------
void Logic::waitForRestart() noexcept
{
    if (myHung) { return; } // Already stopped kicking the watchdog: nothing more to do

    // The one extra pass kicked the watchdog and let the reply go out. Whether the restart comes
    // from mcumgr (the normal case) or, if that fails, from the watchdog (the static_assert in
    // factory::Zephyr::createBoot() keeps mcumgr's own restart ahead of the watchdog's timeout),
    // not kicking any longer makes it happen soon either way
    mySerialDriver->print("\r\nRestart is about to happen: stopping the watchdog kicks, the board "
                          "will restart soon\r\n");
    myHung = true;
}

// --------------------------------------------------------------------------------
void Logic::shutDown() noexcept
{
    stopSelfTest(); // A restart is coming: the self-test is not finished
    myTimerDriver->stop();
    myBlinkState = false;
    myStatusLed->write(false);
}
} // namespace logic
