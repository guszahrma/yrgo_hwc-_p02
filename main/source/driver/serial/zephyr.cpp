/**
 * @file Zephyr serial driver implementation.
 */

#include <cerrno>
#include <cstdint>
#include <cstring>

#include <zephyr/device.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>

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

/** Check whether a byte ends a line. */
constexpr bool endsLine(const unsigned char byte) noexcept
{ return ('\n' == byte) || ('\r' == byte); }

// The receive thread: one for the whole program, used by the first object with the interrupt API.
// A cooperative priority, above the main thread's (0): it takes the input while the main thread
// waits for its output to be sent, and runs until it has sorted what was received.
constexpr std::size_t ReceiveStackSize{1024U};
constexpr int ReceivePriority{K_PRIO_COOP(CONFIG_NUM_COOP_PRIORITIES - 1)};

K_KERNEL_STACK_DEFINE(receiveStack, ReceiveStackSize);
k_thread receiveThreadData;
atomic_t receiveThreadTaken{ATOMIC_INIT(0)}; // 1 while an object has the thread
} // namespace

// --------------------------------------------------------------------------------
Zephyr::Zephyr(const device* uart) noexcept
    : myUart{uart}
    , myReady{false}
    , myTxMutex{}
    , myInterruptDriven{false}
    , myHasThread{false}
    , myRxSem{}
    , myRxRing{}
    , myRxStorage{}
    , myTextRing{}
    , myTextStorage{}
    , mySmpBuf{}
    , mySmpLen{0U}
    , myAtLineStart{true}
    , myInternalBuf{}
    , myInternalLen{0U}
    , myPortOpen{false}
    , myIsSmpLine{false}
{
    k_mutex_init(&myTxMutex);
    k_sem_init(&myRxSem, 0U, 1U);
    ring_buf_init(&myRxRing, RxBufLen, myRxStorage);
    ring_buf_init(&myTextRing, RxBufLen, myTextStorage);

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

    // Receive by interrupt and sort in the receive thread, so bytes arriving while the main thread
    // is busy are kept.
    if (0 == uart_irq_callback_user_data_set(myUart, onInterrupt, this))
    {
        myInterruptDriven = true;
        if (atomic_cas(&receiveThreadTaken, 0, 1))
        {
            myHasThread = true;
            (void)k_thread_create(&receiveThreadData, receiveStack,
                                  K_KERNEL_STACK_SIZEOF(receiveStack), receiveThread, this, nullptr,
                                  nullptr, ReceivePriority, 0, K_NO_WAIT);
            (void)k_thread_name_set(&receiveThreadData, "serial_rx");
        }
        uart_irq_rx_enable(myUart);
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
    if (myHasThread)
    {
        k_thread_abort(&receiveThreadData);
        (void)atomic_clear(&receiveThreadTaken);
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
    k_sem_give(&self->myRxSem);
}

// --------------------------------------------------------------------------------
void Zephyr::receiveThread(void* param, void*, void*) noexcept
{
    auto* self{static_cast<Zephyr*>(param)};
    while (true)
    {
        (void)k_sem_take(&self->myRxSem, K_FOREVER);
        unsigned char byte{};
        while (1U == ring_buf_get(&self->myRxRing, &byte, 1U))
        {
            self->sortByte(byte);
        }
    }
}

// --------------------------------------------------------------------------------
void Zephyr::sortByte(const unsigned char byte) noexcept
{
    if (myAtLineStart)
    {
        myIsSmpLine   = startsSmpFrame(byte);
        myAtLineStart = false;
    }

    if (myIsSmpLine)
    {
        if (endsLine(byte))
        {
            // An SMP frame goes to the firmware update module, not echoed and not to Logic.
#if defined(CONFIG_FUZ_SMP)
            (void)fuz_receive_smp_frame(mySmpBuf, mySmpLen);
#endif
            mySmpLen      = 0U;
            myAtLineStart = true;
        }
        else if (sizeof(mySmpBuf) > mySmpLen) { mySmpBuf[mySmpLen++] = byte; }
        return;
    }

    // Text that does not fit is dropped, as in onInterrupt()
    (void)ring_buf_put(&myTextRing, &byte, 1U);
    if (endsLine(byte)) { myAtLineStart = true; }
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

    // Without the receive thread, sort what has arrived here: from the interrupt's ring buffer
    // (another object has the thread), or by polling. uart_poll_in() returns 0 when a character was
    // read and -1 when there is none (non-blocking).
    if (!myHasThread)
    {
        if (myInterruptDriven)
        {
            while (1U == ring_buf_get(&myRxRing, &byte, 1U))
            {
                sortByte(byte);
            }
        }
        else
        {
            while (0 == uart_poll_in(myUart, &byte))
            {
                sortByte(byte);
            }
        }
    }

    // A monitor has just opened the port (DTR set): drop the text received before. When the PC
    // opens a USB serial port with echo on, it sends the app's waiting output straight back, which
    // would otherwise end up in front of the first command. Only USB serial ports (CDC ACM) report
    // DTR.
    std::uint32_t dtr{};
    if (0 == uart_line_ctrl_get(myUart, UART_LINE_CTRL_DTR, &dtr))
    {
        const bool portOpen{0U != dtr};
        if (portOpen && !myPortOpen)
        {
            while (1U == ring_buf_get(&myTextRing, &byte, 1U)) {}
            myInternalLen = 0U;
        }
        myPortOpen = portOpen;
    }

    while (1U == ring_buf_get(&myTextRing, &byte, 1U))
    {
        if (endsLine(byte))
        {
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
            // Echo the character so the user sees what they type.
            write(&byte, 1U);
            myInternalBuf[myInternalLen++] = static_cast<char>(byte);
        }
    }
    return false;
}
} // namespace driver::serial
