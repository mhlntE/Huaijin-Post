cmake_minimum_required(VERSION 3.21)

# MinGW subprocesses can lose Unicode paths when opening compiler intermediates.
# Stream assembly and invoke ld directly for explicit GCC builds on those paths.
if(CMAKE_HOST_WIN32 AND DEFINED CMAKE_C_COMPILER AND
   "${CMAKE_SOURCE_DIR}${CMAKE_BINARY_DIR}$ENV{TEMP}$ENV{TMP}$ENV{TMPDIR}" MATCHES "[^ -~]")
    get_filename_component(post_compiler_name "${CMAKE_C_COMPILER}" NAME)
    string(TOLOWER "${post_compiler_name}" post_compiler_name)
    if(post_compiler_name MATCHES "^(.*-)?gcc(\\.exe)?$")
        execute_process(
            COMMAND "${CMAKE_C_COMPILER}" -dumpmachine
            RESULT_VARIABLE post_compiler_result
            OUTPUT_VARIABLE post_compiler_target
            OUTPUT_STRIP_TRAILING_WHITESPACE
            ERROR_QUIET
        )
        if(post_compiler_result EQUAL 0 AND post_compiler_target MATCHES "mingw")
            # Keep GCC compiler-ID intermediates in its relative working directory.
            list(APPEND CMAKE_C_COMPILER_ID_FLAGS_ALWAYS "-save-temps=obj")
            set(post_link_specs "${CMAKE_BINARY_DIR}/huaijin-mingw-link.specs")
            file(WRITE "${post_link_specs}" "*linker:\nld\n\n")
            string(APPEND CMAKE_C_FLAGS_INIT " \"-pipe\" -fno-use-linker-plugin \"-specs=${post_link_specs}\"")
        endif()
    endif()
endif()

project(huaijin-post VERSION 0.5.1 LANGUAGES C)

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

include(cmake/HuaijinDependencies.cmake)
hjpost_add_dependencies("${CMAKE_CURRENT_SOURCE_DIR}")

set(hjpost_sources
    src/v2/adapter.c
    src/v2/codex.c
    src/v2/codex_win.h
    src/v2/json.c
    src/v2/main.c
    src/v2/platforms.c
    src/v2/policy.c
    src/v2/runtime.h
    src/v2/session.c
    src/v2/store.c)
add_executable(hjpost ${hjpost_sources})
target_include_directories(hjpost PRIVATE src/v2)
target_link_libraries(hjpost PRIVATE hjpost_deps)
if(WIN32)
    target_sources(hjpost PRIVATE src/v2/cage.c)
    target_link_libraries(hjpost PRIVATE bcrypt shell32 advapi32 ws2_32 wintrust crypt32)
    enable_language(RC)
    set(icon_build_dir "${CMAKE_CURRENT_BINARY_DIR}/hjpost-resources")
    set(icon_script "${icon_build_dir}/hjpost.rc")
    set(icon_image "${icon_build_dir}/hjpost.ico")
    add_custom_target(hjpost_icon_inputs
        COMMAND "${CMAKE_COMMAND}" -E make_directory "${icon_build_dir}"
        COMMAND "${CMAKE_COMMAND}" -E copy_if_different
            "${CMAKE_CURRENT_SOURCE_DIR}/src/v2/hjpost.rc"
            "${CMAKE_CURRENT_SOURCE_DIR}/assets/hjpost.ico"
            "${icon_build_dir}"
        BYPRODUCTS "${icon_script}" "${icon_image}"
        VERBATIM)
    if(MINGW)
        # windres passes the input to GCC, which can lose a Unicode absolute path.
        set(icon_object_name hjpost-icon.obj)
        set(icon_compile_args -O coff hjpost.rc "${icon_object_name}")
    else()
        set(icon_object_name hjpost-icon.res)
        set(icon_compile_args /nologo /fo "${icon_object_name}" hjpost.rc)
    endif()
    set(icon_object "${icon_build_dir}/${icon_object_name}")
    add_custom_command(OUTPUT "${icon_object}"
        COMMAND "${CMAKE_RC_COMPILER}" ${icon_compile_args}
        DEPENDS "${icon_script}" "${icon_image}"
        WORKING_DIRECTORY "${icon_build_dir}"
        VERBATIM)
    set_source_files_properties("${icon_object}" PROPERTIES EXTERNAL_OBJECT TRUE)
    add_custom_target(hjpost_icon DEPENDS "${icon_object}")
    add_dependencies(hjpost_icon hjpost_icon_inputs)
    add_dependencies(hjpost hjpost_icon)
    add_dependencies(huaijin-post hjpost_icon)
    target_sources(hjpost PRIVATE "${icon_object}")
    target_sources(huaijin-post PRIVATE "${icon_object}")
endif()
if(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(hjpost PRIVATE -Wall -Wextra -Wpedantic -Wconversion)
elseif(MSVC)
    target_compile_options(hjpost PRIVATE /utf-8)
endif()

set(hjpost_lua_scripts
    lua/bridge.lua
    lua/cage_gui.lua
    lua/cli.lua
    lua/codex.lua
    lua/common.lua
    lua/gui.lua
    lua/gui_app.lua
    lua/gui_status.lua
    lua/hosts.lua
    lua/mail.lua
    lua/main.lua
    lua/mcp.lua
    lua/policy.lua
    lua/provider.lua
    lua/registry.lua
    lua/service.lua
    lua/station.lua)
list(TRANSFORM hjpost_lua_scripts PREPEND "${CMAKE_CURRENT_SOURCE_DIR}/")
foreach(script IN LISTS hjpost_lua_scripts)
    if(NOT EXISTS "${script}")
        message(FATAL_ERROR "Missing required hjpost Lua resource: ${script}")
    endif()
endforeach()

add_custom_target(hjpost_lua_resources ALL
    COMMAND "${CMAKE_COMMAND}" -E make_directory "$<TARGET_FILE_DIR:hjpost>/lua"
    COMMAND "${CMAKE_COMMAND}" -E copy_if_different
        ${hjpost_lua_scripts} "$<TARGET_FILE_DIR:hjpost>/lua"
    DEPENDS ${hjpost_lua_scripts}
    VERBATIM)
add_dependencies(hjpost hjpost_lua_resources)

install(TARGETS hjpost RUNTIME DESTINATION .)
install(FILES ${hjpost_lua_scripts} DESTINATION lua)
install(FILES THIRD_PARTY.md DESTINATION .)
install(FILES licenses/musl-COPYRIGHT.txt DESTINATION licenses)

if(BUILD_TESTING)
    find_package(Python3 3.9 COMPONENTS Interpreter QUIET)
    if(Python3_Interpreter_FOUND)
        function(hjpost_add_unittest name label timeout)
            set(test_temp "${CMAKE_CURRENT_SOURCE_DIR}/.local/v4/ctest/${name}")
            file(MAKE_DIRECTORY "${test_temp}")
            add_test(NAME "${name}"
                COMMAND "${Python3_EXECUTABLE}" -B -m unittest -v ${ARGN}
                WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/tests")
            set_tests_properties("${name}" PROPERTIES
                LABELS "${label}"
                REQUIRED_FILES "$<TARGET_FILE:hjpost>;$<TARGET_FILE_DIR:hjpost>/lua/main.lua"
                ENVIRONMENT "HJPOST_TEST_EXE=$<TARGET_FILE:hjpost>;HJPOST_TEST_LUA=;HJPOST_HOST_TEST_DRIVER=;HJPOST_OFFLINE=ON;TEMP=${test_temp};TMP=${test_temp};TMPDIR=${test_temp}"
                TIMEOUT "${timeout}")
        endfunction()

        set(hjpost_v2_tests test_v2_codex test_v2_policy test_v2_runtime)
        if(CMAKE_HOST_WIN32 AND WIN32)
            list(APPEND hjpost_v2_tests test_v2_host test_v2_mail test_v2_registry test_v2_service)
        else()
            message(STATUS "Native Codex host integration tests (V2–V5) require Windows")
        endif()
        hjpost_add_unittest(V2-unittest V2 300 ${hjpost_v2_tests})

        if(CMAKE_HOST_WIN32 AND WIN32)
            hjpost_add_unittest(V3-cli-unittest V3 240 test_v3_cli test_v3_session)
            set_property(TEST V3-cli-unittest APPEND PROPERTY
                REQUIRED_FILES "$<TARGET_FILE_DIR:hjpost>/lua/cli.lua")
            hjpost_add_unittest(V3-pickup-unittest V3 180 test_v3_pickup test_v3_hosts)
            hjpost_add_unittest(V3-upgrade-unittest V3 180 test_v3_upgrade)
            set_tests_properties(V3-upgrade-unittest PROPERTIES
                SKIP_REGULAR_EXPRESSION "OK \\(skipped=[0-9]+\\)")
        endif()
        hjpost_add_unittest(V4-protocol-unittest V4 180 test_v4_bridge test_v4_provider test_v4_mcp)
        hjpost_add_unittest(V5-bridge-unittest V5 120 test_v5_bridge)
        set_tests_properties(V5-bridge-unittest PROPERTIES
            FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]")
        hjpost_add_unittest(V5-grok-unittest V5 120 test_v5_grok)
        set_tests_properties(V5-grok-unittest PROPERTIES
            FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]")
        if(CMAKE_HOST_UNIX)
            set(cage_launcher_test_temp "${CMAKE_CURRENT_BINARY_DIR}/cage-launcher-test-tmp")
            file(MAKE_DIRECTORY "${cage_launcher_test_temp}")
            add_test(NAME V5-cage-launcher-unittest
                COMMAND "${Python3_EXECUTABLE}" -B -m unittest -v test_v5_cage_launcher
                WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/tests")
            set_tests_properties(V5-cage-launcher-unittest PROPERTIES
                LABELS V5
                REQUIRED_FILES "${CMAKE_CURRENT_SOURCE_DIR}/tools/cage/guest-launcher.sh"
                ENVIRONMENT "TMPDIR=${cage_launcher_test_temp};TMP=${cage_launcher_test_temp};TEMP=${cage_launcher_test_temp}"
                FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]"
                TIMEOUT 45)
        endif()
        hjpost_add_unittest(V4-storage-unittest V4 120 test_v4_writer test_v4_reads)
        set_tests_properties(V4-storage-unittest PROPERTIES
            FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]")
        if(CMAKE_HOST_WIN32 AND WIN32)
            hjpost_add_unittest(V5-gui-protocol-unittest V5 180 test_v5_gui test_v5_gui_app test_v5_status)
            set_property(TEST V5-gui-protocol-unittest APPEND PROPERTY
                ENVIRONMENT "HJPOST_V5_EXE=$<TARGET_FILE:hjpost>")
            set_property(TEST V5-gui-protocol-unittest APPEND PROPERTY REQUIRED_FILES
                "$<TARGET_FILE_DIR:hjpost>/lua/gui.lua"
                "$<TARGET_FILE_DIR:hjpost>/lua/gui_app.lua"
                "$<TARGET_FILE_DIR:hjpost>/lua/gui_status.lua")
            set_tests_properties(V5-gui-protocol-unittest PROPERTIES
                FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]")
            hjpost_add_unittest(V5-antigravity-unittest V5 120 test_v5_antigravity)
            set_tests_properties(V5-antigravity-unittest PROPERTIES
                FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]")
            hjpost_add_unittest(V5-antigravity-standby-unittest V5 120 test_antigravity_standby)
            set_tests_properties(V5-antigravity-standby-unittest PROPERTIES
                FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]")
            hjpost_add_unittest(V5-cage-gui-unittest V5 120 test_v5_cage_gui)
            set_property(TEST V5-cage-gui-unittest APPEND PROPERTY REQUIRED_FILES
                "$<TARGET_FILE_DIR:hjpost>/lua/cage_gui.lua")
            set_tests_properties(V5-cage-gui-unittest PROPERTIES
                FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]")
            # Keep the supported Node releases aligned with tools/dsh/package.json.
            find_program(HJPOST_DSH_NODE NAMES node NO_CACHE)
            set(hjpost_dsh_node_version "")
            if(HJPOST_DSH_NODE)
                execute_process(COMMAND "${HJPOST_DSH_NODE}" --version
                    TIMEOUT 5
                    RESULT_VARIABLE hjpost_dsh_node_result
                    OUTPUT_VARIABLE hjpost_dsh_node_output
                    OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
                if(hjpost_dsh_node_result STREQUAL "0" AND
                   hjpost_dsh_node_output MATCHES "^v([0-9]+[.][0-9]+[.][0-9]+)$")
                    set(hjpost_dsh_node_version "${CMAKE_MATCH_1}")
                endif()
            endif()
            if((hjpost_dsh_node_version VERSION_GREATER_EQUAL "24.22.3" AND
                hjpost_dsh_node_version VERSION_LESS "25") OR
                hjpost_dsh_node_version VERSION_GREATER_EQUAL "26.13.1")
                hjpost_add_unittest(V5-dsh-unittest V5 120 test_v5_dsh)
                set_property(TEST V5-dsh-unittest APPEND PROPERTY
                    ENVIRONMENT "HJPOST_TEST_NODE=${HJPOST_DSH_NODE}")
                set_tests_properties(V5-dsh-unittest PROPERTIES
                    FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]")
            else()
                message(STATUS "V5 DSH unittest requires Node.js 24.22.3–24.x or 26.13.1 and later")
            endif()
            hjpost_add_unittest(V4-adapter-unittest V4 240 test_v4_adapter test_v4_station test_v4_platforms)
            hjpost_add_unittest(V4-hub-unittest V4 180 test_v4_hub)
            hjpost_add_unittest(V4-cage-unittest V4 180 test_v4_cage)
            add_test(NAME V4-icon-unittest
                COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_v4_icon.py")
            set_tests_properties(V4-icon-unittest PROPERTIES
                LABELS V4
                REQUIRED_FILES "$<TARGET_FILE:hjpost>;$<TARGET_FILE:huaijin-post>;${CMAKE_CURRENT_SOURCE_DIR}/assets/hjpost.ico"
                ENVIRONMENT "HJPOST_TEST_EXE=$<TARGET_FILE:hjpost>;HJPOST_TEST_LEGACY_EXE=$<TARGET_FILE:huaijin-post>;HJPOST_TEST_ICON=${CMAKE_CURRENT_SOURCE_DIR}/assets/hjpost.ico"
                TIMEOUT 30)
            hjpost_add_unittest(V4-contention-unittest V4 180 test_v4_service_contention test_v4_idle)
            set_tests_properties(V4-contention-unittest PROPERTIES
                FAIL_REGULAR_EXPRESSION "OK [(]skipped=[1-9][0-9]*[)]")
            set_tests_properties(V4-hub-unittest PROPERTIES
                SKIP_REGULAR_EXPRESSION "OK \\(skipped=[0-9]+\\)")
        endif()

    else()
        message(STATUS "Python 3.9 or newer is required to register V2–V5 unittest in CTest")
    endif()
endif()
