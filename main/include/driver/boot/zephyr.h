/**
 * @file Zephyr boot driver header
 */
#pragma once

#include "driver/boot/interface.h"

namespace driver::boot
{
/**
 * @brief Zephyr boot driver: an adapter to the firmware update module (fuz).
 *
 * Each method calls one function in the module and translates its answer; the state is in MCUboot
 * and the module, not here. Only for boards where the module is built in (CONFIG_FUZ).
 */
class Zephyr final : public Interface
{
public:
    /**
     * @brief Default constructor
     */
    Zephyr() noexcept = default;

    /**
     * @brief Default destructor
     */
    ~Zephyr() noexcept override = default;

    /**
     * @brief Get the version of the running image
     *
     * @return The version of the running image, 0.0.0+0 if it cannot be read
     */
    Version version() const noexcept override;

    /**
     * @brief Check if the running image is confirmed
     *
     * @return True if the image is confirmed and is kept after a reset, false if it is being
     *         tested and the previous image comes back at the next reset
     */
    bool isConfirmed() const noexcept override;

    /**
     * @brief Get the version of the image in the second slot, if there is one
     *
     * @param[out] version The version of the image in the second slot (unchanged if there is none)
     *
     * @return True if the second slot holds an image and its version was read, false otherwise
     */
    bool secondaryVersion(Version& version) const noexcept override;

    /**
     * @brief Confirm the running image, so it is kept after the next reset
     *
     * @return Confirmed, AlreadyConfirmed, NotAllowed if only the client may confirm on this
     *         board, or Failed if the confirmation could not be written
     */
    ConfirmResult confirm() noexcept override;

    /**
     * @brief Check if this board can be updated
     *
     * @return Always true: the driver is only used where the module is built in
     */
    bool isUpdateSupported() const noexcept override;

    /**
     * @brief Check if the image in the second slot will be started as a test at the next reset
     *
     * @return True if the image in the second slot is marked for test, false if it is not or if
     *         this cannot be read
     */
    bool isSecondaryPending() const noexcept override;

    /**
     * @brief Check if a restart has been requested for a firmware update
     *
     * @return True if a restart has been requested, false otherwise
     */
    bool isRestartRequested() const noexcept override;

    /**
     * @brief Report that the shutdown is done, so the restart may go ahead
     *
     * @return True if the restart goes ahead, false if none was requested or it is too late
     */
    bool setReadyForRestart() noexcept override;

    /**
     * @brief Reject the running image and restart, so the bootloader goes back to the previous one
     *
     * Does not return if the restart goes ahead.
     *
     * @return False if the image could not be reverted, for example because it is already confirmed
     */
    bool revert() noexcept override;

    Zephyr(const Zephyr&)            = delete;
    Zephyr(Zephyr&&)                 = delete;
    Zephyr& operator=(const Zephyr&) = delete;
    Zephyr& operator=(Zephyr&&)      = delete;
};
} // namespace driver::boot
