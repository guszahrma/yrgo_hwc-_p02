/**
 * @file Zephyr serial driver
 */
#pragma once

#include <cstddef>
#include <cstdint>
#include <zephyr/device.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/ring_buffer.h>

#include "driver/serial/interface.h"

namespace driver::serial
{
/**
 * @brief Serial driver for Zephyr: an interrupt and a receive thread take the input, output by
 *        polling (uart_poll_out).
 *
 * Used with the console device (zephyr,console = USB-C on the Nano ESP32), but works with any
 * UART device. The interrupt moves received bytes into a ring buffer and wakes the receive thread,
 * which splits them into lines: text goes to a second ring buffer that readLine() reads, SMP frames
 * (see below) go straight to the firmware update module. The thread has a higher priority than the
 * main thread, so input is taken while the main thread prints. A UART
 * without the interrupt API is read by polling (uart_poll_in) in readLine() instead, and only one
 * object gets the receive thread; others are read in readLine() too.
 *
 * With the firmware update module's SMP transport (CONFIG_FUZ_SMP), lines that start with an SMP
 * frame's first byte (0x06 or 0x04) are passed to the module instead of being returned by
 * readLine(), and the module's responses are written to the same UART.
 */
class Zephyr final : public Interface
{
public:
    /**
     * @brief Construct a new Zephyr object
     *
     * @param[in] uart UART device to use, e.g. DEVICE_DT_GET(DT_CHOSEN(zephyr_console))
     */
    explicit Zephyr(const device* uart) noexcept;

    /**
     * @brief Destroy the Zephyr object: stops the receive interrupt, which holds a pointer to it.
     */
    ~Zephyr() noexcept override;

    /**
     * @brief Print function
     *
     * @param[in] text Pointer to the C-string to be printed.
     */
    void print(const char* text) noexcept override;

    /**
     * @brief Non-blocking ReadLine function.
     *
     * @param[out] buffer Pointer to the buffer where the completed string will be stored.
     * @param[in] maxSize Maximum number of bytes to read into the buffer.
     *
     * @return true If a full line (terminated by \n or \r) was successfully buffered and copied
     * else return false.
     */
    bool readLine(char* buffer, std::size_t maxSize) noexcept override;

    Zephyr(const Zephyr&)            = delete;
    Zephyr(Zephyr&&)                 = delete;
    Zephyr& operator=(const Zephyr&) = delete;
    Zephyr& operator=(Zephyr&&)      = delete;

private:
    /**
     * @brief Interrupt handler: moves the received bytes into the ring buffer and wakes the
     *        receive thread.
     *
     * @param[in] uart The UART device.
     * @param[in] param The Zephyr object (user data).
     */
    static void onInterrupt(const device* uart, void* param) noexcept;

    /**
     * @brief The receive thread: sorts the bytes from the interrupt's ring buffer, for ever.
     *
     * @param[in] param The Zephyr object.
     */
    static void receiveThread(void* param, void*, void*) noexcept;

    /**
     * @brief Sort one received byte: an SMP frame's bytes are collected and passed to the firmware
     *        update module at the end of the line, text bytes go to myTextRing.
     *
     * Called by one context only: the receive thread, or readLine() when there is none.
     *
     * @param[in] byte The byte received.
     */
    void sortByte(unsigned char byte) noexcept;

    /**
     * @brief Write bytes to the UART in one piece: no other write gets in between.
     *
     * @param[in] data Bytes to write.
     * @param[in] len Number of bytes in @p data.
     */
    void write(const std::uint8_t* data, std::size_t len) noexcept;

    /**
     * @brief Write one SMP frame from the firmware update module (fuz_write_fn).
     *
     * @param[in] data The frame, a whole line.
     * @param[in] len Number of bytes in @p data.
     * @param[in] param The Zephyr object (user data).
     *
     * @return 0 on success, negative errno on failure.
     */
    static int writeSmpFrame(const std::uint8_t* data, std::size_t len, void* param) noexcept;

    /** UART device (from devicetree). */
    const device* const myUart;

    /** True if the device was ready in the constructor. */
    bool myReady;

    /** Held while bytes are written, so that print() and the firmware update module's SMP
     *  responses (written from mcumgr's thread) never end up inside each other. */
    k_mutex myTxMutex;

    /** True if bytes are received by the interrupt, false if read by polling. */
    bool myInterruptDriven;

    /** True if this object has the receive thread (only one object can). */
    bool myHasThread;

    /** Given by the interrupt when it has put bytes into myRxRing. */
    k_sem myRxSem;

    static constexpr std::size_t RxBufLen{256U};

    /** Bytes received by the interrupt and not yet sorted by the receive thread. */
    ring_buf myRxRing;

    /** Storage of myRxRing. */
    std::uint8_t myRxStorage[RxBufLen];

    /** Text bytes sorted out of the input and not yet read by readLine(). */
    ring_buf myTextRing;

    /** Storage of myTextRing. */
    std::uint8_t myTextStorage[RxBufLen];

    static constexpr std::size_t InternalBufLen{256U};

    /** The SMP frame being received (one line, without its line break). */
    std::uint8_t mySmpBuf[InternalBufLen];

    /** Current number of bytes in mySmpBuf. */
    std::size_t mySmpLen;

    /** True when the next byte sorted starts a line. */
    bool myAtLineStart;

    /** Internal buffer to accumulate the characters of a text line. */
    char myInternalBuf[InternalBufLen];

    /** Current number of bytes stored in the internal buffer. */
    std::size_t myInternalLen;

    /** True while a monitor has the port open (DTR set), as seen at the last readLine(). */
    bool myPortOpen;

    /** True while the line being sorted is an SMP frame, not text. */
    bool myIsSmpLine;
};
} // namespace driver::serial