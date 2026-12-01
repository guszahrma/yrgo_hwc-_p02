/**
 * @brief Ztest for boot::Zephyr on native_sim: how it translates the answers of the firmware update
 *        module (fuz), whose functions are FFF fakes.
 */
#include <cerrno>
#include <initializer_list>

#include <zephyr/fff.h>
#include <zephyr/ztest.h>

#include <fuz/fuz.h>

#include "driver/boot/zephyr.h"

DEFINE_FFF_GLOBALS;

FAKE_VALUE_FUNC(int, fuz_get_running_version, struct mcuboot_img_sem_ver*);
FAKE_VALUE_FUNC(int, fuz_get_secondary_version, struct mcuboot_img_sem_ver*);
FAKE_VALUE_FUNC(bool, fuz_is_confirmed);
FAKE_VALUE_FUNC(int, fuz_confirm);
FAKE_VALUE_FUNC(int, fuz_revert);
FAKE_VALUE_FUNC(int, fuz_is_secondary_pending);
FAKE_VALUE_FUNC(bool, fuz_is_restart_requested);
FAKE_VALUE_FUNC(int, fuz_set_ready_for_restart);

namespace
{
using driver::boot::ConfirmResult;
using driver::boot::Version;

/**
 * @brief Fake of the version functions: every field has another value, and needs its whole size.
 */
int giveVersion(struct mcuboot_img_sem_ver* version)
{
    *version = {201U, 202U, 60003U, 4000000004U};
    return 0;
}

/**
 * @brief Check that a version is the one from giveVersion().
 */
void expectGivenVersion(const Version& version)
{
    zassert_equal(201U, version.major);
    zassert_equal(202U, version.minor);
    zassert_equal(60003U, version.revision);
    zassert_equal(4000000004U, version.build);
}

/**
 * @brief Reset the fakes before each test.
 *
 * @param[in] fixture Not used.
 */
void resetFakes(void* fixture)
{
    (void)fixture;
    RESET_FAKE(fuz_get_running_version);
    RESET_FAKE(fuz_get_secondary_version);
    RESET_FAKE(fuz_is_confirmed);
    RESET_FAKE(fuz_confirm);
    RESET_FAKE(fuz_revert);
    RESET_FAKE(fuz_is_secondary_pending);
    RESET_FAKE(fuz_is_restart_requested);
    RESET_FAKE(fuz_set_ready_for_restart);
    FFF_RESET_HISTORY();
}
} // namespace

ZTEST_SUITE(boot_zephyr, nullptr, nullptr, resetFakes, nullptr, nullptr);

ZTEST(boot_zephyr, test_version_is_the_running_one)
{
    fuz_get_running_version_fake.custom_fake = giveVersion;

    expectGivenVersion(driver::boot::Zephyr{}.version());
}

ZTEST(boot_zephyr, test_version_is_zero_if_it_cannot_be_read)
{
    fuz_get_running_version_fake.return_val = -EIO;

    const Version version{driver::boot::Zephyr{}.version()};
    zassert_equal(0U, version.major);
    zassert_equal(0U, version.minor);
    zassert_equal(0U, version.revision);
    zassert_equal(0U, version.build);
}

ZTEST(boot_zephyr, test_is_confirmed)
{
    const driver::boot::Zephyr boot{};

    zassert_false(boot.isConfirmed());
    fuz_is_confirmed_fake.return_val = true;
    zassert_true(boot.isConfirmed());
}

ZTEST(boot_zephyr, test_secondary_version)
{
    Version version{};
    fuz_get_secondary_version_fake.custom_fake = giveVersion;

    zassert_true(driver::boot::Zephyr{}.secondaryVersion(version));
    expectGivenVersion(version);
    zassert_equal(0U, fuz_get_running_version_fake.call_count);
}

ZTEST(boot_zephyr, test_secondary_version_is_unchanged_without_an_image)
{
    const driver::boot::Zephyr boot{};
    Version version{7U, 0U, 0U, 0U};

    // No image, not implemented, and a read error: the caller only sees that there is no version
    for (const int error : {-ENOENT, -ENOTSUP, -EIO})
    {
        fuz_get_secondary_version_fake.return_val = error;
        zassert_false(boot.secondaryVersion(version));
        zassert_equal(7U, version.major);
    }
}

ZTEST(boot_zephyr, test_confirm_results)
{
    driver::boot::Zephyr boot{};

    fuz_confirm_fake.return_val = 0;
    zassert_true(ConfirmResult::Confirmed == boot.confirm());
    fuz_confirm_fake.return_val = -EALREADY;
    zassert_true(ConfirmResult::AlreadyConfirmed == boot.confirm());
    fuz_confirm_fake.return_val = -EPERM;
    zassert_true(ConfirmResult::NotAllowed == boot.confirm());
    fuz_confirm_fake.return_val = -EIO;
    zassert_true(ConfirmResult::Failed == boot.confirm());
}

ZTEST(boot_zephyr, test_update_is_supported)
{ zassert_true(driver::boot::Zephyr{}.isUpdateSupported()); }

ZTEST(boot_zephyr, test_secondary_pending)
{
    const driver::boot::Zephyr boot{};

    fuz_is_secondary_pending_fake.return_val = 1;
    zassert_true(boot.isSecondaryPending());
    fuz_is_secondary_pending_fake.return_val = 0;
    zassert_false(boot.isSecondaryPending());
    fuz_is_secondary_pending_fake.return_val = -EIO;
    zassert_false(boot.isSecondaryPending(), "an error is not a yes");
}

ZTEST(boot_zephyr, test_restart_requested)
{
    const driver::boot::Zephyr boot{};

    zassert_false(boot.isRestartRequested());
    fuz_is_restart_requested_fake.return_val = true;
    zassert_true(boot.isRestartRequested());
}

ZTEST(boot_zephyr, test_ready_for_restart)
{
    driver::boot::Zephyr boot{};

    zassert_true(boot.setReadyForRestart());
    fuz_set_ready_for_restart_fake.return_val = -ENOENT;
    zassert_false(boot.setReadyForRestart(), "too late, or not requested");
}

ZTEST(boot_zephyr, test_revert_that_returns_has_failed)
{
    fuz_revert_fake.return_val = -EALREADY;

    zassert_false(driver::boot::Zephyr{}.revert());
    zassert_equal(1U, fuz_revert_fake.call_count);
    zassert_equal(0U, fuz_confirm_fake.call_count);
}
