cmake_minimum_required(VERSION 3.20)
project(varp_workbench LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

include(CTest)

add_executable(varp_native_probe native/bootstrap_probe.cpp)
target_compile_options(varp_native_probe PRIVATE -Wall -Wextra -Wpedantic)
add_test(NAME varp_native_probe COMMAND varp_native_probe)

add_executable(varp_contract_probe native/contract_probe.cpp)
target_include_directories(varp_contract_probe PRIVATE "${CMAKE_SOURCE_DIR}/native")
target_compile_options(varp_contract_probe PRIVATE -Wall -Wextra -Wpedantic)
add_test(NAME varp_contract_probe COMMAND varp_contract_probe)

set(
  DRAMSIM3_ROOT
  "${CMAKE_SOURCE_DIR}/build/deps/DRAMsim3"
  CACHE PATH
  "Pinned DRAMsim3 checkout"
)
option(
  VARP_G10_DRAMSIM_INSTRUMENTATION
  "Use the exact locally patched G10 DRAMsim3 worktree"
  OFF
)
if(EXISTS "${DRAMSIM3_ROOT}/CMakeLists.txt")
  set(CMAKE_POLICY_VERSION_MINIMUM 3.5)
  add_subdirectory("${DRAMSIM3_ROOT}" "${CMAKE_BINARY_DIR}/dramsim3")
endif()

if(TARGET dramsim3 AND VARP_G10_DRAMSIM_INSTRUMENTATION)
  add_executable(
    varp_g10_dramsim_instrumentation_test
    native/g10_dramsim_instrumentation_test.cpp
  )
  target_include_directories(
    varp_g10_dramsim_instrumentation_test PRIVATE
    "${DRAMSIM3_ROOT}/src"
    "${DRAMSIM3_ROOT}/ext/headers"
    "${DRAMSIM3_ROOT}/ext/fmt/include"
  )
  target_compile_options(
    varp_g10_dramsim_instrumentation_test PRIVATE
    -Wall -Wextra -Wpedantic -Werror
  )
  target_link_libraries(
    varp_g10_dramsim_instrumentation_test PRIVATE dramsim3
  )
  add_test(
    NAME varp_g10_dramsim_instrumentation_test
    COMMAND
      varp_g10_dramsim_instrumentation_test
      "${CMAKE_SOURCE_DIR}/configs/dram/g10_ddr3l_4gb_x8_1600.ini"
  )

  add_executable(
    varp_g10_evidence_writer_test
    native/g10_evidence_writer.cpp
    native/g10_evidence_writer_test.cpp
  )
  target_include_directories(
    varp_g10_evidence_writer_test PRIVATE
    "${CMAKE_SOURCE_DIR}/native"
    "${DRAMSIM3_ROOT}/src"
    "${DRAMSIM3_ROOT}/ext/headers"
    "${DRAMSIM3_ROOT}/ext/fmt/include"
  )
  target_compile_options(
    varp_g10_evidence_writer_test PRIVATE
    -Wall -Wextra -Wpedantic -Werror
  )
  target_link_libraries(
    varp_g10_evidence_writer_test PRIVATE dramsim3
  )
  add_test(
    NAME varp_g10_evidence_writer_test
    COMMAND varp_g10_evidence_writer_test
  )
endif()

set(G10_RTL_SOURCE "" CACHE FILEPATH "Generated G10CosimTop Verilog")
set(G10_CHANNELS "" CACHE STRING "Elaborated G10 channel count")
set(G10_TOPOLOGY "" CACHE STRING "G10 topology: direct or linked")
if(G10_RTL_SOURCE)
  if(NOT EXISTS "${G10_RTL_SOURCE}")
    message(FATAL_ERROR "G10_RTL_SOURCE does not exist: ${G10_RTL_SOURCE}")
  endif()
  if(NOT G10_CHANNELS MATCHES "^(1|2|4)$")
    message(FATAL_ERROR "G10_CHANNELS must be 1, 2, or 4")
  endif()
  if(NOT G10_TOPOLOGY MATCHES "^(direct|linked)$")
    message(FATAL_ERROR "G10_TOPOLOGY must be direct or linked")
  endif()
  if(NOT TARGET dramsim3)
    message(FATAL_ERROR "G10 requires the pinned DRAMsim3 target")
  endif()
  if(NOT VARP_G10_DRAMSIM_INSTRUMENTATION)
    message(
      FATAL_ERROR
      "G10 requires VARP_G10_DRAMSIM_INSTRUMENTATION=ON "
      "and the patched DRAMsim3-g10 root"
    )
  endif()
  if(NOT CMD_TRACE)
    message(FATAL_ERROR "G10 scientific cosim requires CMD_TRACE=ON")
  endif()
  find_package(OpenSSL REQUIRED COMPONENTS Crypto)
  find_package(verilator REQUIRED HINTS "/usr/share/verilator")
  if(G10_TOPOLOGY STREQUAL "linked")
    set(G10_LINKED_VALUE 1)
  else()
    set(G10_LINKED_VALUE 0)
  endif()
  add_executable(
    varp_g10_cosim
    native/g06_adapter.cpp
    native/g10_adapter.cpp
    native/g10_evidence_writer.cpp
    native/g10_workload.cpp
    native/g10_manager_core.cpp
    native/g10_cosim.cpp
  )
  target_include_directories(
    varp_g10_cosim PRIVATE
    "${CMAKE_SOURCE_DIR}/native"
    "${DRAMSIM3_ROOT}/src"
    "${DRAMSIM3_ROOT}/ext/headers"
    "${DRAMSIM3_ROOT}/ext/fmt/include"
  )
  target_compile_definitions(
    varp_g10_cosim PRIVATE
    "VARP_G10_CHANNELS=${G10_CHANNELS}"
    "VARP_G10_LINKED=${G10_LINKED_VALUE}"
  )
  target_compile_options(
    varp_g10_cosim PRIVATE
    "-ffile-prefix-map=${CMAKE_SOURCE_DIR}=/varp/source"
    "-ffile-prefix-map=${CMAKE_BINARY_DIR}=/varp/build"
  )
  set_source_files_properties(
    native/g10_cosim.cpp
    PROPERTIES COMPILE_OPTIONS "-Wall;-Wextra;-Wpedantic;-Werror"
  )
  target_link_libraries(varp_g10_cosim PRIVATE dramsim3 OpenSSL::Crypto)
  verilate(
    varp_g10_cosim
    SOURCES "${G10_RTL_SOURCE}"
    VERILATOR_ARGS --threads 1 -Wno-fatal
  )
endif()

if(EXISTS "${CMAKE_SOURCE_DIR}/native/g06_adapter_test.cpp")
  add_executable(
    varp_g06_adapter_test
    native/g06_adapter.cpp
    native/g06_adapter_test.cpp
  )
  target_include_directories(
    varp_g06_adapter_test PRIVATE "${CMAKE_SOURCE_DIR}/native"
  )
  target_compile_options(
    varp_g06_adapter_test PRIVATE -Wall -Wextra -Wpedantic -Werror
  )
  add_test(NAME varp_g06_adapter_test COMMAND varp_g06_adapter_test)
endif()

add_executable(
  varp_g10_adapter_test
  native/g06_adapter.cpp
  native/g10_adapter.cpp
  native/g10_adapter_test.cpp
)
target_include_directories(
  varp_g10_adapter_test PRIVATE "${CMAKE_SOURCE_DIR}/native"
)
target_compile_options(
  varp_g10_adapter_test PRIVATE -Wall -Wextra -Wpedantic -Werror
)
add_test(NAME varp_g10_adapter_test COMMAND varp_g10_adapter_test)

add_executable(
  varp_g10_workload_test
  native/g06_adapter.cpp
  native/g10_adapter.cpp
  native/g10_workload.cpp
  native/g10_workload_test.cpp
)
target_include_directories(
  varp_g10_workload_test PRIVATE "${CMAKE_SOURCE_DIR}/native"
)
target_compile_options(
  varp_g10_workload_test PRIVATE -Wall -Wextra -Wpedantic -Werror
)
add_test(NAME varp_g10_workload_test COMMAND varp_g10_workload_test)

add_executable(
  varp_g10_manager_core_test
  native/g06_adapter.cpp
  native/g10_adapter.cpp
  native/g10_workload.cpp
  native/g10_manager_core.cpp
  native/g10_manager_core_test.cpp
)
target_include_directories(
  varp_g10_manager_core_test PRIVATE "${CMAKE_SOURCE_DIR}/native"
)
target_compile_options(
  varp_g10_manager_core_test PRIVATE -Wall -Wextra -Wpedantic -Werror
)
add_test(NAME varp_g10_manager_core_test COMMAND varp_g10_manager_core_test)

set(G06_RTL_SOURCE "" CACHE FILEPATH "Generated G06CosimTop Verilog")
set(G06_CHANNELS "" CACHE STRING "Elaborated G06 channel count")
if(G06_RTL_SOURCE)
  if(NOT EXISTS "${G06_RTL_SOURCE}")
    message(FATAL_ERROR "G06_RTL_SOURCE does not exist: ${G06_RTL_SOURCE}")
  endif()
  if(NOT G06_CHANNELS MATCHES "^(1|2|4)$")
    message(FATAL_ERROR "G06_CHANNELS must be 1, 2, or 4")
  endif()
  if(NOT TARGET dramsim3)
    message(FATAL_ERROR "G06 requires the pinned DRAMsim3 target")
  endif()
  find_package(verilator REQUIRED HINTS "/usr/share/verilator")
  add_executable(
    varp_g06_cosim
    native/g06_adapter.cpp
    native/g06_cosim.cpp
  )
  target_include_directories(
    varp_g06_cosim PRIVATE
    "${CMAKE_SOURCE_DIR}/native"
    "${DRAMSIM3_ROOT}/src"
    "${DRAMSIM3_ROOT}/ext/headers"
    "${DRAMSIM3_ROOT}/ext/fmt/include"
  )
  target_compile_definitions(
    varp_g06_cosim PRIVATE "VARP_G06_CHANNELS=${G06_CHANNELS}"
  )
  target_compile_options(
    varp_g06_cosim PRIVATE
    "-ffile-prefix-map=${CMAKE_SOURCE_DIR}=/varp/source"
    "-ffile-prefix-map=${CMAKE_BINARY_DIR}=/varp/build"
  )
  set_source_files_properties(
    native/g06_adapter.cpp
    native/g06_cosim.cpp
    PROPERTIES COMPILE_OPTIONS "-Wall;-Wextra;-Wpedantic;-Werror"
  )
  target_link_libraries(varp_g06_cosim PRIVATE dramsim3)
  verilate(
    varp_g06_cosim
    SOURCES "${G06_RTL_SOURCE}"
    TRACE_FST
    VERILATOR_ARGS --threads 1 -Wno-fatal
  )
endif()
