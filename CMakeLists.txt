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
if(EXISTS "${DRAMSIM3_ROOT}/CMakeLists.txt")
  set(CMAKE_POLICY_VERSION_MINIMUM 3.5)
  add_subdirectory("${DRAMSIM3_ROOT}" "${CMAKE_BINARY_DIR}/dramsim3")
endif()
