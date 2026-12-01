# Ztest for P02's boot::Zephyr on native_sim, with fakes of the firmware update module's functions (run
# with Twister, see docs/contributing.md).

cmake_minimum_required(VERSION 3.20.0)

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(p02_test_boot)

# P02's shared code: the driver under test lives in main/ (shared with the ESP-IDF build).
set(P02_ROOT_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../../../..)

# Only the module's header: its functions are fakes here.
target_include_directories(app PRIVATE
    ${P02_ROOT_DIR}/main/include
    ${P02_ROOT_DIR}/modules/fuz/include
)

target_sources(app PRIVATE
    src/main.cpp
    ${P02_ROOT_DIR}/main/source/driver/boot/zephyr.cpp
)
