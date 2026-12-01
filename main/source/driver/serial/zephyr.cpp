/**
 * @file Zephyr serial driver implementation.
 */

#include <cerrno>
#include <cstdint>
#include <cstring>

#include <zephyr/device.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>

#if defined(CONFIG_FUZ_SMP)
#include <fuz/fuz.h>
#endif

#include "driver/serial/zephyr.h"

namespace driver::serial
{
namespace
{
/**
 * @brief Check whether a byte starts an SMP frame (0x06 first frame, 0x04 continuation).
 *
 * @param[in] byte The first byte of a line.
 *
 * @return true if the line is an SMP frame and the SMP transport is built in.
 */
constexpr bool startsSmpFrame(const unsigned char byte) noexcept
{
#if defined(CONFIG_FUZ_SMP)
    return (0x06U == byte) || (0x04U == byte);
#else
    (void)byte;
    return false;
#endif
}
} // namespace

// --------------------------------------------------------------------------------
Zephyr::Zephyr(const device* uart) noexcept
    : myUart{uart}
    , myReady{false}
    , myTxMutex{}
    , myInterruptDriven{false}
    , myRxRing{}
    , myRxStorage{}
    , myInternalBuf{}
    , myInternalLen{0U}
    , myPortOpen{false}
    , myIsSmpLine{false}
{
    k_mutex_init(&myTxMutex);

    if (nullptr == myUart)
    {
        printk("Zephyr serial: no UART device given.\n");
        return;
    }

    // The device is started by Zephyr at boot; only check that it is ready.
    if (!device_is_ready(myUart))
    {
        printk("Zephyr serial: UART device %s is not ready.\n", myUart->name);
        return;
    }

    // Receive by interrupt, so bytes arriving between two readLine() calls are kept.
    ring_buf_init(&myRxRing, RxBufLen, myRxStorage);
    if (0 == uart_irq_callback_user_data_set(myUart, onInterrupt, this))
    {
        uart_irq_rx_enable(myUart);
        myInterruptDriven = true;
    }

    myReady = true;

#if defined(CONFIG_FUZ_SMP)
    // The module writes its SMP responses through this object, so it must outlive every request.
    if (0 != fuz_init(writeSmpFrame, this))
    {
        printk("Zephyr serial: the firmware update module's SMP transport is not set up.\n");
    }
#endif
}

// --------------------------------------------------------------------------------
Zephyr::~Zephyr() noexcept
{
    if (myInterruptDriven)
    {
        uart_irq_rx_disable(myUart);
        uart_irq_callback_user_data_set(myUart, nullptr, nullptr);
    }
}

// --------------------------------------------------------------------------------
void Zephyr::onInterrupt(const device* uart, void* param) noexcept
{
    auto* self{static_cast<Zephyr*>(param)};

    while ((0 < uart_irq_update(uart)) && (0 < uart_irq_rx_ready(uart)))
    {
        std::uint8_t data[16U];
        const int count{uart_fifo_read(uart, data, sizeof(data))};
        if (0 >= count) { break; }

        // Bytes that do not fit are dropped, as a full line would be anyway.
        ring_buf_put(&self->myRxRing, data, static_cast<std::uint32_t>(count));
    }
}

// --------------------------------------------------------------------------------
bool Zephyr::readByte(unsigned char& byte) noexcept
{
    if (myInterruptDriven) { return 1U == ring_buf_get(&myRxRing, &byte, 1U); }

    // uart_poll_in() returns 0 when a character was read and -1 when there is none (non-blocking).
    return 0 == uart_poll_in(myUart, &byte);
}

// --------------------------------------------------------------------------------
int Zephyr::writeSmpFrame(const std::uint8_t* data, std::size_t len, void* param) noexcept
{
    auto* self{static_cast<Zephyr*>(param)};
    if ((nullptr == self) || (!self->myReady) || (nullptr == data)) { return -EINVAL; }

    self->write(data, len);
    return 0;
}

// --------------------------------------------------------------------------------
void Zephyr::write(const std::uint8_t* data, std::size_t len) noexcept
{
    // uart_poll_out() waits for each byte to be sent, so the mutex is held for the whole write:
    // at 115200 baud (the Nucleo's UART) about 87 us per byte, ~2 ms for a line of text and
    // ~11 ms for an SMP frame (127 bytes). USB serial ports (the Nano) are much faster.
    (void)k_mutex_lock(&myTxMutex, K_FOREVER);
    for (std::size_t i{}; i < len; ++i)
    {
        uart_poll_out(myUart, data[i]);
    }
    (void)k_mutex_unlock(&myTxMutex);
}

// --------------------------------------------------------------------------------
void Zephyr::print(const char* text) noexcept
{
    if ((!myReady) || (nullptr == text)) { return; }

    write(reinterpret_cast<const std::uint8_t*>(text), std::strlen(text));
}

// --------------------------------------------------------------------------------
bool Zephyr::readLine(char* buffer, std::size_t maxSize) noexcept
{
    if ((!myReady) || (nullptr == buffer) || (0U == maxSize)) { return false; }

    unsigned char byte{};

    // A monitor has just opened the port (DTR set): drop what was received before. When the PC
    // opens a USB serial port with echo on, it sends the app's waiting output straight back, which
    // would otherwise end up in front of the first command. Only USB serial ports (CDC ACM) report
    // DTR.
    std::uint32_t dtr{};
    if (0 == uart_line_ctrl_get(myUart, UART_LINE_CTRL_DTR, &dtr))
    {
        const bool portOpen{0U != dtr};
        if (portOpen && !myPortOpen)
        {
            while (readByte(byte)) {}
            myInternalLen = 0U;
            myIsSmpLine   = false;
        }
        myPortOpen = portOpen;
    }

    while (readByte(byte))
    {
        if (('\n' == byte) || ('\r' == byte))
        {
            if (myIsSmpLine)
            {
                // An SMP frame goes to the firmware update module, not echoed and not to Logic.
#if defined(CONFIG_FUZ_SMP)
                (void)fuz_receive_smp_frame(reinterpret_cast<const std::uint8_t*>(myInternalBuf),
                                            myInternalLen);
#endif
                myInternalLen = 0U;
                myIsSmpLine   = false;
                continue;
            }

            // Echo a line break so the next output starts on a new line.
            static constexpr std::uint8_t lineBreak[]{'\r', '\n'};
            write(lineBreak, sizeof(lineBreak));

            if (0U < myInternalLen)
            {
                const std::size_t bytesToCopy{(maxSize - 1U) > myInternalLen ? myInternalLen
                                                                             : (maxSize - 1U)};

                for (std::size_t i{}; i < bytesToCopy; ++i)
                {
                    buffer[i] = myInternalBuf[i];
                }
                buffer[bytesToCopy] = '\0';

                myInternalLen = 0U;
                return true;
            }
        }
        else if ((InternalBufLen - 1U) > myInternalLen)
        {
            if (0U == myInternalLen) { myIsSmpLine = startsSmpFrame(byte); }

            // Echo the character so the user sees what they type; SMP frames are not echoed.
            if (!myIsSmpLine) { write(&byte, 1U); }
            myInternalBuf[myInternalLen++] = static_cast<char>(byte);
        }
    }
    return false;
}
} // namespace driver::serial