/**
 * @file Zephyr boot driver implementation
 */
#include <cerrno>

#include <fuz/fuz.h>

#include "driver/boot/zephyr.h"

namespace driver::boot
{
namespace
{
// --------------------------------------------------------------------------------
Version toVersion(const mcuboot_img_sem_ver& version) noexcept
{ return {version.major, version.minor, version.revision, version.build_num}; }
} // namespace

// --------------------------------------------------------------------------------
Version Zephyr::version() const noexcept
{
    mcuboot_img_sem_ver version{};

    if (0 != fuz_get_running_version(&version)) { return {}; }

    return toVersion(version);
}

// --------------------------------------------------------------------------------
bool Zephyr::isConfirmed() const noexcept { return fuz_is_confirmed(); }

// --------------------------------------------------------------------------------
bool Zephyr::secondaryVersion(Version& version) const noexcept
{
    mcuboot_img_sem_ver secondary{};

    if (0 != fuz_get_secondary_version(&secondary)) { return false; }

    version = toVersion(secondary);
    return true;
}

// --------------------------------------------------------------------------------
ConfirmResult Zephyr::confirm() noexcept
{
    switch (fuz_confirm())
    {
        case 0:
            return ConfirmResult::Confirmed;
        case -EALREADY:
            return ConfirmResult::AlreadyConfirmed;
        case -EPERM:
            return ConfirmResult::NotAllowed;
        default:
            return ConfirmResult::Failed;
    }
}

// --------------------------------------------------------------------------------
bool Zephyr::isUpdateSupported() const noexcept { return true; }

// --------------------------------------------------------------------------------
bool Zephyr::isSecondaryPending() const noexcept
{
    // Not a conversion to bool: an error is a negative number, which would be true
    return (1 == fuz_is_secondary_pending());
}

// --------------------------------------------------------------------------------
bool Zephyr::isRestartRequested() const noexcept { return fuz_is_restart_requested(); }

// --------------------------------------------------------------------------------
bool Zephyr::setReadyForRestart() noexcept { return (0 == fuz_set_ready_for_restart()); }

// --------------------------------------------------------------------------------
bool Zephyr::revert() noexcept
{
    // Only returns if the image was not reverted, whatever the error
    (void)fuz_revert();
    return false;
}
} // namespace driver::boot
