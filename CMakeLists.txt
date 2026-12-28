cmake_minimum_required(VERSION 3.21)

# MinGW subprocesses can lose Unicode paths when opening compiler intermediates.
# Stream assembly and invoke ld directly for explicit GCC builds on those paths.
if(CMAKE_HOST_WIN32 AND DEFINED CMAKE_C_COMPILER AND
   "${CMAKE_SOURCE_DIR}${CMAKE_BINARY_DIR}$ENV{TEMP}$ENV{TMP}$ENV{TMPDIR}" MATCHES "[^ -~]")
    get_filename_component(post_compiler_name "${CMAKE_C_COMPILER}" NAME)
    if(post_compiler_name MATCHES "^(.*-)?gcc(\\.exe)?$")
        execute_process(
            COMMAND "${CMAKE_C_COMPILER}" -dumpmachine
            RESULT_VARIABLE post_compiler_result
            OUTPUT_VARIABLE post_compiler_target
            OUTPUT_STRIP_TRAILING_WHITESPACE
            ERROR_QUIET
        )
        if(post_compiler_result EQUAL 0 AND post_compiler_target MATCHES "mingw")
            set(post_link_specs "${CMAKE_BINARY_DIR}/huaijin-mingw-link.specs")
            file(WRITE "${post_link_specs}" "*linker:\nld\n\n")
            string(APPEND CMAKE_C_FLAGS_INIT " \"-pipe\" -fno-use-linker-plugin \"-specs=${post_link_specs}\"")
        endif()
    endif()
endif()

project(huaijin-post VERSION 0.1.0 LANGUAGES C)

set(CMAKE_C_STANDARD 23)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

add_library(huaijin_post_core STATIC src/post.c)
target_include_directories(huaijin_post_core PUBLIC include)

add_executable(huaijin-post src/main.c)
target_link_libraries(huaijin-post PRIVATE huaijin_post_core)

include(CTest)
if(BUILD_TESTING)
    add_executable(test_core tests/test_core.c)
    target_link_libraries(test_core PRIVATE huaijin_post_core)
    add_test(NAME ID-01-routing COMMAND test_core route)
    add_test(NAME ID-02-fork COMMAND test_core fork)
    add_test(NAME ID-03-manual COMMAND test_core manual)
    add_test(NAME ID-04-handoff COMMAND test_core handoff)
    add_test(NAME ID-02-ID-04-task-scope COMMAND test_core task)
    add_test(NAME core-edges COMMAND test_core edge)
endif()

if(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
    foreach(target huaijin_post_core huaijin-post test_core)
        if(TARGET ${target})
            target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
        endif()
    endforeach()
endif()
