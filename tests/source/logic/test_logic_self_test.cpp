/**
 * @brief Unit tests for logic::Logic's simulated self-test after a firmware update (step A4) and
 *        the 'revert' command: pass confirms, fail reverts, skip decides nothing, each only for an
 *        image started as a test, and a decision by hand stops the self-test.
 */
#include <cstddef>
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
/** The self-test's timer: Logic creates the blink timer first, then this one. */
constexpr std::size_t SelfTestTimer{1U};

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

/**
 * @brief Let the self-test's time pass and run one pass of the main loop.
 *
 * @param[in] factory The factory that Logic was created with.
 * @param[in] logic The Logic under test.
 *
 * @return Everything printed to stdout during that pass.
 */
std::string stepAfterSelfTestTime(driver::factory::Stub& factory, logic::Logic& logic)
{
    factory.timer(SelfTestTimer).simulateTimeout();
    return stepWithoutInput(logic);
}

/**
 * @brief Create Logic as at the start of an image that an update started as a test.
 *
 * @param[in] factory The factory to create Logic with.
 * @param[out] logic The created Logic.
 * @param[in] behaviour The stored self-test behaviour ("pass", "fail" or "skip").
 *
 * @return Everything printed to stdout by the constructor.
 */
std::string createTestedImage(driver::factory::Stub& factory, std::unique_ptr<logic::Logic>& logic,
                              const std::string& behaviour)
{
    factory.presetNvsString("selftestmode", behaviour);
    factory.presetBoot(false);
    return createLogic(factory, logic);
}
} // namespace

// ---------------------------------------------------------------------------- when it runs

TEST(LogicSelfTest, ConfirmedImageRunsNoSelfTest)
{
    driver::factory::Stub factory{};
    factory.presetNvsString("selftestmode", "pass");
    std::unique_ptr<logic::Logic> logic{};

    const std::string output{createLogic(factory, logic)};
    EXPECT_FALSE(contains(output, "Self-test running"));
    EXPECT_FALSE(contains(output, "Self-test skipped"));
    EXPECT_FALSE(factory.timer(SelfTestTimer).isRunning());

    stepAfterSelfTestTime(factory, *logic);
    EXPECT_EQ(0U, factory.boot().confirmCount());
}

TEST(LogicSelfTest, NoSelfTestWithoutFirmwareUpdate)
{
    driver::factory::Stub factory{};
    factory.presetNvsString("selftestmode", "fail");
    factory.presetBoot(false, false);
    std::unique_ptr<logic::Logic> logic{};

    const std::string output{createLogic(factory, logic)};
    EXPECT_FALSE(contains(output, "Self-test"));

    stepAfterSelfTestTime(factory, *logic);
    EXPECT_EQ(0U, factory.boot().revertCount());
}

// ---------------------------------------------------------------------------- pass

TEST(LogicSelfTest, PassConfirmsOnlyAfterItsTime)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};

    const std::string started{createTestedImage(factory, logic, "pass")};
    EXPECT_TRUE(contains(started, "Self-test running (simulated): passes in 5 s\r\n"));
    EXPECT_EQ(5000U, factory.timer(SelfTestTimer).periodMs());
    EXPECT_TRUE(factory.timer(SelfTestTimer).isRunning());

    stepWithoutInput(*logic);
    EXPECT_EQ(0U, factory.boot().confirmCount());

    const std::string output{stepAfterSelfTestTime(factory, *logic)};
    EXPECT_TRUE(contains(output, "Self-test passed (simulated)\r\n"));
    EXPECT_TRUE(contains(output, "Firmware v1.0.0+0 confirmed: kept after the next reset\r\n"));
    EXPECT_EQ(1U, factory.boot().confirmCount());
    EXPECT_TRUE(factory.boot().isConfirmed());
    EXPECT_FALSE(factory.timer(SelfTestTimer).isRunning());

    // The result comes once
    stepAfterSelfTestTime(factory, *logic);
    EXPECT_EQ(1U, factory.boot().confirmCount());
}

TEST(LogicSelfTest, PassWhereOnlyTheClientConfirmsLeavesTheDecisionToTheClient)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "pass");
    factory.boot().simulateConfirmResult(driver::boot::ConfirmResult::NotAllowed);

    const std::string output{stepAfterSelfTestTime(factory, *logic)};
    EXPECT_TRUE(contains(output,
                         "Self-test passed (simulated): only the client may confirm on this "
                         "board, waiting for it\r\n"));
    EXPECT_FALSE(contains(output, "Confirm not allowed"));
    EXPECT_FALSE(factory.boot().isConfirmed());
    EXPECT_EQ(0U, factory.boot().revertCount());
}

// ---------------------------------------------------------------------------- fail

TEST(LogicSelfTest, FailShutsDownAndRevertsOnlyAfterItsTime)
{
    driver::factory::Stub factory{};
    factory.presetNvsString("blink_state", "on");
    std::unique_ptr<logic::Logic> logic{};

    const std::string started{createTestedImage(factory, logic, "fail")};
    EXPECT_TRUE(contains(started, "Self-test running (simulated): fails in 5 s\r\n"));

    stepWithoutInput(*logic);
    EXPECT_EQ(0U, factory.boot().revertCount());

    // The LED on, so that the check below sees the shutdown turn it off
    sendCommand(factory, *logic, "on");
    ASSERT_TRUE(factory.statusLed().read());

    const std::string output{stepAfterSelfTestTime(factory, *logic)};
    EXPECT_TRUE(
        contains(output, "Self-test failed: restarting, the previous version comes back\r\n"));
    EXPECT_EQ(1U, factory.boot().revertCount());
    EXPECT_FALSE(factory.timer().isRunning()); // Blinking stopped
    EXPECT_FALSE(factory.statusLed().read());
}

TEST(LogicSelfTest, FailWithNothingToGoBackToContinuesWithTheStoredSettings)
{
    driver::factory::Stub factory{};
    factory.presetNvsString("blink_state", "on");
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "fail");
    factory.boot().simulateRevertFails(true);

    const std::string output{stepAfterSelfTestTime(factory, *logic)};
    EXPECT_TRUE(contains(output, "Revert not possible: the previous version cannot be started, "
                                 "continuing with the stored settings\r\n"));
    EXPECT_TRUE(factory.timer().isRunning()); // Blinking again, as stored
    EXPECT_FALSE(factory.timer(SelfTestTimer).isRunning());
}

// ---------------------------------------------------------------------------- skip

TEST(LogicSelfTest, SkipDecidesNothing)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};

    const std::string started{createTestedImage(factory, logic, "skip")};
    EXPECT_TRUE(contains(started, "Self-test skipped: confirm or revert by hand, or the next "
                                  "reset reverts\r\n"));
    EXPECT_FALSE(factory.timer(SelfTestTimer).isRunning());

    stepAfterSelfTestTime(factory, *logic);
    EXPECT_EQ(0U, factory.boot().confirmCount());
    EXPECT_EQ(0U, factory.boot().revertCount());
}

// ---------------------------------------------------------------------------- decided meanwhile

TEST(LogicSelfTest, ConfirmByHandStopsTheSelfTest)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "fail");

    sendCommand(factory, *logic, "confirm");
    EXPECT_FALSE(factory.timer(SelfTestTimer).isRunning());

    const std::string output{stepAfterSelfTestTime(factory, *logic)};
    EXPECT_FALSE(contains(output, "Self-test"));
    EXPECT_EQ(0U, factory.boot().revertCount());
}

TEST(LogicSelfTest, ConfirmByHandThatIsNotAllowedKeepsTheSelfTest)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "fail");
    factory.boot().simulateConfirmResult(driver::boot::ConfirmResult::NotAllowed);

    sendCommand(factory, *logic, "confirm");
    EXPECT_TRUE(factory.timer(SelfTestTimer).isRunning());

    stepAfterSelfTestTime(factory, *logic);
    EXPECT_EQ(1U, factory.boot().revertCount());
}

TEST(LogicSelfTest, ConfirmedByTheClientMeanwhileGivesNoResult)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "fail");
    factory.boot().simulateConfirmed(true); // As the client's confirm over SMP

    const std::string output{stepAfterSelfTestTime(factory, *logic)};
    EXPECT_TRUE(contains(output, "Self-test stopped: the firmware is already confirmed\r\n"));
    EXPECT_EQ(0U, factory.boot().revertCount());
}

TEST(LogicSelfTest, RestartRequestStopsTheSelfTest)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "pass");
    factory.boot().simulateRestartRequested(true);

    stepWithoutInput(*logic);
    EXPECT_FALSE(factory.timer(SelfTestTimer).isRunning());
}

TEST(LogicSelfTest, DeclinedRestartStartsTheSelfTestAgain)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "pass");
    factory.boot().simulateRestartRequested(true);
    factory.boot().simulateRestartTimedOut(true);

    const std::string declined{stepWithoutInput(*logic)};
    EXPECT_TRUE(contains(declined, "Restart declined (too late)"));
    EXPECT_TRUE(contains(declined, "Self-test running (simulated): passes in 5 s\r\n"));
    EXPECT_TRUE(factory.timer(SelfTestTimer).isRunning());

    stepAfterSelfTestTime(factory, *logic);
    EXPECT_EQ(1U, factory.boot().confirmCount());
}

// ---------------------------------------------------------------------------- hang

TEST(LogicSelfTest, HungProgramGivesNoResult)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "pass");

    sendCommand(factory, *logic, "hang");
    const std::string output{stepAfterSelfTestTime(factory, *logic)};
    EXPECT_FALSE(contains(output, "Self-test passed"));
    EXPECT_EQ(0U, factory.boot().confirmCount()); // The watchdog's restart reverts instead
}

TEST(LogicSelfTest, HungProgramDoesNotRevertEither)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "fail");

    sendCommand(factory, *logic, "hang");
    stepAfterSelfTestTime(factory, *logic);
    EXPECT_EQ(0U, factory.boot().revertCount());
}

// ---------------------------------------------------------------------------- revert

TEST(LogicSelfTest, RevertShutsDownAndReverts)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createTestedImage(factory, logic, "pass");

    const std::string output{sendCommand(factory, *logic, "revert")};
    EXPECT_TRUE(contains(output, "Reverting: restarting, the previous version comes back\r\n"));
    EXPECT_EQ(1U, factory.boot().revertCount());
    EXPECT_FALSE(factory.timer(SelfTestTimer).isRunning());

    stepAfterSelfTestTime(factory, *logic);
    EXPECT_EQ(0U, factory.boot().confirmCount());
}

TEST(LogicSelfTest, RevertOnAConfirmedImageSaysSo)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);

    const std::string output{sendCommand(factory, *logic, "revert")};
    EXPECT_TRUE(contains(output, "Firmware v1.0.0+0 is confirmed: nothing to go back to\r\n"));
    EXPECT_EQ(0U, factory.boot().revertCount());
}

TEST(LogicSelfTest, RevertWithoutFirmwareUpdateIsRefused)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);
    factory.boot().simulateUpdateSupported(false);

    const std::string output{sendCommand(factory, *logic, "revert")};
    EXPECT_TRUE(contains(output, "Firmware update not supported on this board\r\n"));
    EXPECT_EQ(0U, factory.boot().revertCount());
}

TEST(LogicSelfTest, HelpListsRevertOnlyWithFirmwareUpdate)
{
    driver::factory::Stub factory{};
    std::unique_ptr<logic::Logic> logic{};
    createLogic(factory, logic);

    EXPECT_TRUE(contains(sendCommand(factory, *logic, "help"), "  revert  ("));

    factory.boot().simulateUpdateSupported(false);
    EXPECT_FALSE(contains(sendCommand(factory, *logic, "help"), "  revert"));
}
