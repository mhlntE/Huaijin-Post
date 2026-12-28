include_guard(GLOBAL)

option(HJPOST_OFFLINE "Use only verified local dependency archives" "$ENV{HJPOST_OFFLINE}")

function(hjpost_fetch_dependency cache url archive hash_algorithm expected_digest archive_dir probe output)
    file(MAKE_DIRECTORY "${cache}/archives" "${cache}/sources")
    set(archive_file "${cache}/archives/${archive}")
    if(IS_SYMLINK "${archive_file}" OR IS_SYMLINK "${archive_file}.lock")
        message(FATAL_ERROR "Dependency cache contains a symbolic link for ${archive}")
    endif()

    # Separate CMake build trees can share the source project's cache.
    file(LOCK "${archive_file}.lock" GUARD FUNCTION TIMEOUT 180 RESULT_VARIABLE locked)
    if(NOT locked STREQUAL "0")
        message(FATAL_ERROR "Unable to lock dependency ${archive}: ${locked}")
    endif()

    set(actual_digest "")
    if(EXISTS "${archive_file}")
        file(${hash_algorithm} "${archive_file}" actual_digest)
    endif()
    if(NOT actual_digest STREQUAL expected_digest)
        if(HJPOST_OFFLINE)
            message(FATAL_ERROR "Offline dependency archive is missing or has the wrong ${hash_algorithm}: ${archive_file}")
        endif()
        string(RANDOM LENGTH 12 ALPHABET 0123456789abcdef nonce)
        set(staged_archive "${archive_file}.${nonce}.part")
        file(DOWNLOAD "${url}" "${staged_archive}" TLS_VERIFY ON
            INACTIVITY_TIMEOUT 30 TIMEOUT 90 STATUS download_status)
        list(GET download_status 0 download_code)
        if(NOT download_code EQUAL 0)
            file(REMOVE "${staged_archive}")
            list(GET download_status 1 download_message)
            message(FATAL_ERROR "Unable to download dependency ${archive}: ${download_message}")
        endif()
        file(${hash_algorithm} "${staged_archive}" staged_digest)
        if(NOT staged_digest STREQUAL expected_digest)
            file(REMOVE "${staged_archive}")
            message(FATAL_ERROR "Downloaded dependency ${archive} failed ${hash_algorithm} verification")
        endif()
        file(RENAME "${staged_archive}" "${archive_file}")
    endif()

    string(SUBSTRING "${expected_digest}" 0 12 digest_prefix)
    set(bundle "${cache}/sources/${archive_dir}-${digest_prefix}")
    set(source "${bundle}/${archive_dir}")
    if(NOT EXISTS "${source}/${probe}")
        if(EXISTS "${bundle}" OR IS_SYMLINK "${bundle}")
            message(FATAL_ERROR "Incomplete extracted dependency ${bundle}. Remove that cache entry and reconfigure.")
        endif()
        string(RANDOM LENGTH 12 ALPHABET 0123456789abcdef nonce)
        set(stage "${bundle}.${nonce}.part")
        file(MAKE_DIRECTORY "${stage}")
        file(ARCHIVE_EXTRACT INPUT "${archive_file}" DESTINATION "${stage}")
        if(NOT EXISTS "${stage}/${archive_dir}/${probe}")
            message(FATAL_ERROR "Unexpected source layout in ${archive}")
        endif()
        file(RENAME "${stage}" "${bundle}")
    endif()
    set(${output} "${source}" PARENT_SCOPE)
endfunction()

function(hjpost_add_dependencies project_source)
    set(cache "${project_source}/.local/v2/deps")
    hjpost_fetch_dependency("${cache}"
        "https://www.lua.org/ftp/lua-5.5.1.tar.gz" "lua-5.5.1.tar.gz"
        SHA256 "1c4b4068d67061f2a2231ad2b5422e77acea1487ea9890f6320af614f4373dce"
        "lua-5.5.1" "src/lua.h" lua_root)
    hjpost_fetch_dependency("${cache}"
        "https://sqlite.org/2026/sqlite-amalgamation-3550000.zip" "sqlite-amalgamation-3550000.zip"
        SHA3_256 "d1ae05ff834bde94ce8d795034d3727ea12fae09711b96703539ba580b824214"
        "sqlite-amalgamation-3550000" "sqlite3.c" sqlite_root)
    hjpost_fetch_dependency("${cache}"
        "https://codeload.github.com/DaveGamble/cJSON/tar.gz/refs/tags/v1.7.19" "cJSON-1.7.19.tar.gz"
        SHA256 "7fa616e3046edfa7a28a32d5f9eacfd23f92900fe1f8ccd988c1662f30454562"
        "cJSON-1.7.19" "cJSON.c" cjson_root)

    set(lua_sources
        lapi.c lauxlib.c lbaselib.c lcode.c lcorolib.c lctype.c ldblib.c ldebug.c ldo.c
        ldump.c lfunc.c lgc.c linit.c liolib.c llex.c lmathlib.c lmem.c loadlib.c
        lobject.c lopcodes.c loslib.c lparser.c lstate.c lstring.c lstrlib.c ltable.c
        ltablib.c ltm.c lundump.c lutf8lib.c lvm.c lzio.c)
    list(TRANSFORM lua_sources PREPEND "${lua_root}/src/")
    add_library(hjpost_lua STATIC ${lua_sources})
    target_include_directories(hjpost_lua SYSTEM PUBLIC "${lua_root}/src")

    add_library(hjpost_sqlite STATIC "${sqlite_root}/sqlite3.c")
    target_include_directories(hjpost_sqlite SYSTEM PUBLIC "${sqlite_root}")
    target_compile_definitions(hjpost_sqlite PRIVATE SQLITE_OMIT_LOAD_EXTENSION)

    add_library(hjpost_cjson STATIC "${cjson_root}/cJSON.c")
    target_include_directories(hjpost_cjson SYSTEM PUBLIC "${cjson_root}")

    set_target_properties(hjpost_lua hjpost_sqlite hjpost_cjson PROPERTIES
        C_STANDARD 99 C_STANDARD_REQUIRED ON C_EXTENSIONS ON)
    if(NOT WIN32)
        find_package(Threads REQUIRED)
        target_compile_definitions(hjpost_lua PRIVATE LUA_USE_POSIX)
        target_link_libraries(hjpost_lua PRIVATE m)
        target_link_libraries(hjpost_sqlite PRIVATE Threads::Threads m)
        target_link_libraries(hjpost_cjson PRIVATE m)
    endif()

    add_library(hjpost_deps INTERFACE)
    target_link_libraries(hjpost_deps INTERFACE hjpost_lua hjpost_sqlite hjpost_cjson)
endfunction()
