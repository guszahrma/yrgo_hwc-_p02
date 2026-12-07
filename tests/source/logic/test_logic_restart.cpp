/**
 * @brief Unit tests for logic::Logic's shutdown before a restart for a firmware update (step A3):
 *        the lines, the shutdown, rejected commands, a declined restart, a restart that does
 *        not come, and a request that waits for 'ready' (user-confirm).
 */
#include <cstdint>
#include <memory>
#include <string>

#include "driver/factory/stub.h"
#include "logic/logic.h"
#include "logic/logic_test_helpers.h"
#include "gtest/gtest.h"

using logic_test::contains;
using logic_test::createLogic;
using logic_test::sendCommand;

namespace
{
/** Version of the image in the second slot in these tests. */
constexpr driver::boot::Version SecondaryVersion{2U, 0U, 0U, 0U};

/**
 * @brief Run one pass of the main loop without input and return what was printed.
 *
 * @param[in] logic The Logic under test.
 *
 * @return Everything printed to stdout during one step().
 */
std::string stepWithoutInput(logic::Logic& logic)
{
    testing::internal::CaptureStdout();
    logic.step();
    return testing::internal::GetCapturedStdout();
}
} // namespace

// ---------------------------------------------------------------------------- shutdown

TEST(LogicRestart, NothingHappensWithoutARestartRequest)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);

    const std::string output{stepWithoutInput(*logic)};
    EXPECT_FALSE(contains(output, "Preparing for restart"));
    EXPECT_EQ(0U, factory.boot().setReadyForRestartCount());
}

TEST(LogicRestart, RestartRequestShutsDownAndReportsReady)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    sendCommand(factory, *logic, "on");
    sendCommand(factory, *logic, "blink on");
    factory.boot().simulateRestartRequested(true);

    const std::string output{stepWithoutInput(*logic)};
    // The stubs print their own lines in between, so check each line and their order
    const auto preparing{output.find("Preparing for restart: firmware not changed\r\n")};
    const auto ready{output.find("Ready for restart\r\n")};
    ASSERT_NE(std::string::npos, preparing);
    ASSERT_NE(std::string::npos, ready);
    EXPECT_LT(preparing, ready);
    EXPECT_FALSE(factory.statusLed().read());
    EXPECT_FALSE(factory.timer().isRunning());
    EXPECT_EQ(1U, factory.boot().setReadyForRestartCount());
    EXPECT_FALSE(factory.boot().isRestartRequested());
    EXPECT_FALSE(contains(output, "Restart declined"));
}

TEST(LogicRestart, RestartRequestNamesTheImageMarkedForTest)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    factory.boot().simulateSecondary(true, SecondaryVersion);
    factory.boot().simulateSecondaryPending(true);
    factory.boot().simulateRestartRequested(true);

    const std::string output{stepWithoutInput(*logic)};
    EXPECT_TRUE(contains(output, "Preparing for restart: v2.0.0+0 will be started as a test\r\n"));
}

TEST(LogicRestart, ShutdownHappensOncePerRequest)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    factory.boot().simulateRestartRequested(true);

    stepWithoutInput(*logic);
    const std::string output{stepWithoutInput(*logic)};
    EXPECT_FALSE(contains(output, "Preparing for restart"));
    EXPECT_EQ(1U, factory.boot().setReadyForRestartCount());
}

// ---------------------------------------------------------------------------- after "ready"

TEST(LogicRestart, CommandsAreRejectedUntilTheRestart)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic);

    std::string output{sendCommand(factory, *logic, "store")};
    EXPECT_TRUE(contains(output, "Preparing for restart: command rejected\r\n"));
    EXPECT_FALSE(contains(output, "Handling 'store'"));
    std::string blinkState{};
    EXPECT_FALSE(factory.nvs().getString("blink_state", blinkState));

    output = sendCommand(factory, *logic, "on");
    EXPECT_TRUE(contains(output, "Preparing for restart: command rejected\r\n"));
    EXPECT_FALSE(factory.statusLed().read());
}

TEST(LogicRestart, WatchdogIsKickedWhileWaitingForTheRestart)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic);

    const std::uint32_t kicksAtReady{factory.watchdog().kickCount()};
    stepWithoutInput(*logic);
    EXPECT_EQ(kicksAtReady + 1U, factory.watchdog().kickCount());
}

TEST(LogicRestart, WatchdogRestartsTheBoardIfTheRestartDoesNotCome)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic); // "Ready for restart"

    // One more pass kicks the watchdog, then gives up: Logic does not wait any longer than that
    const std::string output{stepWithoutInput(*logic)};
    EXPECT_TRUE(contains(
        output, "Restart is about to happen: stopping the watchdog kicks, the board will restart "
                "soon\r\n"));

    // No kicks after that: on the board, the watchdog now restarts the system
    const std::uint32_t kicksAtGivingUp{factory.watchdog().kickCount()};
    const std::string nextOutput{stepWithoutInput(*logic)};
    EXPECT_EQ(kicksAtGivingUp, factory.watchdog().kickCount());
    EXPECT_FALSE(contains(nextOutput, "about to happen"));
}

// ---------------------------------------------------------------------------- declined

TEST(LogicRestart, DeclinedRestartContinuesWithTheStoredSettings)
{
    driver::factory::Stub factory{};
    factory.presetNvsString("blink_state", "on");
    factory.presetNvsString("blink_period", "300");
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    sendCommand(factory, *logic, "period 200"); // Not stored: lost, as at a reset
    factory.boot().simulateRestartTimedOut(true);
    factory.boot().simulateRestartRequested(true);

    const std::string output{stepWithoutInput(*logic)};
    EXPECT_TRUE(contains(output, "Ready for restart\r\n"));
    EXPECT_TRUE(contains(output, "Restart declined (too late): firmware not changed, continuing "
                                 "with the stored settings\r\n"));
    EXPECT_TRUE(contains(output, "Loading stored user settings..."));
    EXPECT_TRUE(factory.timer().isRunning());
    EXPECT_EQ(300U, factory.timer().periodMs());
    EXPECT_FALSE(factory.statusLed().read());
}

TEST(LogicRestart, CommandsWorkAgainAfterADeclinedRestart)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    factory.boot().simulateRestartTimedOut(true);
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic);

    const std::string output{sendCommand(factory, *logic, "on")};
    EXPECT_FALSE(contains(output, "command rejected"));
    EXPECT_TRUE(factory.statusLed().read());
}

TEST(LogicRestart, NewRequestAfterADeclinedRestartShutsDownAgain)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    factory.boot().simulateRestartTimedOut(true);
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic);

    factory.boot().simulateRestartTimedOut(false);
    factory.boot().simulateRestartRequested(true);
    const std::string output{stepWithoutInput(*logic)};
    EXPECT_TRUE(contains(output, "Ready for restart\r\n"));
    EXPECT_FALSE(contains(output, "Restart declined"));
    EXPECT_EQ(2U, factory.boot().setReadyForRestartCount());
}

// ---------------------------------------------------------------------------- user-confirm

namespace
{
/**
 * @brief Create Logic with the stored restart request behaviour user-confirm.
 *
 * @param[in] factory The factory to create Logic with.
 * @param[out] logic The created Logic.
 */
void createUserConfirm(driver::factory::Stub& factory, std::unique_ptr<logic::Logic>& logic)
{
    factory.presetNvsString("restartmode", "user-confirm");
    createLogic(factory, logic);
}
} // namespace

TEST(LogicRestartUserConfirm, RequestWaitsForReadyAndRunsOn)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createUserConfirm(factory, logic);
    sendCommand(factory, *logic, "blink on");
    factory.boot().simulateSecondary(true, SecondaryVersion);
    factory.boot().simulateSecondaryPending(true);
    factory.boot().simulateRestartRequested(true);

    const std::string output{stepWithoutInput(*logic)};
    EXPECT_TRUE(contains(output, "Restart requested: v2.0.0+0 will be started as a test\r\n"
                                 "Type 'ready' to shut down and let it go ahead\r\n"));
    EXPECT_FALSE(contains(output, "Preparing for restart"));
    EXPECT_EQ(0U, factory.boot().setReadyForRestartCount());
    EXPECT_TRUE(factory.timer().isRunning());

    // Commands still work while it waits
    const std::string onOutput{sendCommand(factory, *logic, "on")};
    EXPECT_FALSE(contains(onOutput, "command rejected"));
    EXPECT_TRUE(factory.statusLed().read());
}

TEST(LogicRestartUserConfirm, RequestIsAnnouncedOnce)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createUserConfirm(factory, logic);
    factory.boot().simulateRestartRequested(true);

    stepWithoutInput(*logic);
    const std::string output{stepWithoutInput(*logic)};
    EXPECT_FALSE(contains(output, "Restart requested"));
}

TEST(LogicRestartUserConfirm, ReadyShutsDownAndReportsReady)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createUserConfirm(factory, logic);
    sendCommand(factory, *logic, "on");
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic);

    const std::string output{sendCommand(factory, *logic, "ready")};
    EXPECT_TRUE(contains(output, "Preparing for restart: firmware not changed\r\n"));
    EXPECT_TRUE(contains(output, "Ready for restart\r\n"));
    EXPECT_FALSE(factory.statusLed().read());
    EXPECT_EQ(1U, factory.boot().setReadyForRestartCount());

    // From here on as with auto-confirm: commands are rejected until the restart
    const std::string next{sendCommand(factory, *logic, "on")};
    EXPECT_TRUE(contains(next, "Preparing for restart: command rejected\r\n"));
}

TEST(LogicRestartUserConfirm, ReadyWithoutARequestDoesNothing)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createUserConfirm(factory, logic);
    sendCommand(factory, *logic, "on");

    const std::string output{sendCommand(factory, *logic, "ready")};
    EXPECT_TRUE(contains(output, "No restart requested: nothing to confirm\r\n"));
    EXPECT_EQ(0U, factory.boot().setReadyForRestartCount());
    EXPECT_TRUE(factory.statusLed().read());
}

TEST(LogicRestartUserConfirm, RequestThatTimesOutIsDeclinedAndRunsOn)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createUserConfirm(factory, logic);
    sendCommand(factory, *logic, "on");
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic);

    // fuz has answered the client busy: the request is gone
    factory.boot().simulateRestartRequested(false);
    const std::string output{stepWithoutInput(*logic)};
    EXPECT_TRUE(contains(output, "Restart request not confirmed in time: declined, firmware not "
                                 "changed\r\n"));
    EXPECT_TRUE(factory.statusLed().read());
    EXPECT_EQ(0U, factory.boot().setReadyForRestartCount());

    const std::string ready{sendCommand(factory, *logic, "ready")};
    EXPECT_TRUE(contains(ready, "No restart requested"));
}

TEST(LogicRestartUserConfirm, ReadyTooLateContinuesWithTheStoredSettings)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createUserConfirm(factory, logic);
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic);

    // The time limit passes between the check and 'ready'
    factory.boot().simulateRestartTimedOut(true);
    const std::string output{sendCommand(factory, *logic, "ready")};
    EXPECT_TRUE(contains(output, "Restart declined (too late)"));
    EXPECT_FALSE(contains(output, "not confirmed in time"));
}

TEST(LogicRestartUserConfirm, ANewRequestIsAnnouncedAgain)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createUserConfirm(factory, logic);
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic);
    factory.boot().simulateRestartRequested(false);
    stepWithoutInput(*logic);

    factory.boot().simulateRestartRequested(true);
    const std::string output{stepWithoutInput(*logic)};
    EXPECT_TRUE(contains(output, "Restart requested: firmware not changed\r\n"));
}

TEST(LogicRestartUserConfirm, SwitchingToAutoConfirmWhileWaitingShutsDownOnce)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createUserConfirm(factory, logic);
    factory.boot().simulateRestartRequested(true);
    stepWithoutInput(*logic);

    // The request is still there: the next pass confirms it at once, and too late
    factory.boot().simulateRestartTimedOut(true);
    std::string output{sendCommand(factory, *logic, "restartmode auto-confirm")};
    output += stepWithoutInput(*logic);
    EXPECT_TRUE(contains(output, "Restart declined (too late)"));
    EXPECT_EQ(1U, factory.boot().setReadyForRestartCount());

    // The request is gone, and was already reported as declined: no second line
    const std::string next{stepWithoutInput(*logic)};
    EXPECT_FALSE(contains(next, "not confirmed in time"));
}
