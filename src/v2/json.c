#include "runtime.h"

#include <lauxlib.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum { JSON_DEPTH = 64, JSON_LIMIT = 16 * 1024 * 1024 };

static char array_meta;
static char null_value;
static char output_meta;

typedef struct {
    lua_State *L;
    char *bytes;
    size_t count;
    size_t capacity;
} json_output;

typedef struct {
    lua_State *L;
    const unsigned char *cursor;
    const unsigned char *end;
} parser;

static int invalid(lua_State *L, const char *code)
{
    lua_pushstring(L, code);
    return lua_error(L);
}

static bool continuation(unsigned char byte)
{
    return (byte & 0xc0) == 0x80;
}

static size_t utf8_size(const unsigned char *start, size_t available)
{
    if (available == 0) {
        return 0;
    }
    const unsigned char first = start[0];
    if (first < 0x80) {
        return 1;
    }
    if (available < 2 || !continuation(start[1])) {
        return 0;
    }
    const unsigned char second = start[1];
    if (first >= 0xc2 && first <= 0xdf) {
        return 2;
    }
    if (available < 3 || !continuation(start[2])) {
        return 0;
    }
    if (first >= 0xe0 && first <= 0xef) {
        if ((first == 0xe0 && second < 0xa0) || (first == 0xed && second >= 0xa0)) {
            return 0;
        }
        return 3;
    }
    if (available < 4 || !continuation(start[3]) || first < 0xf0 || first > 0xf4 ||
        (first == 0xf0 && second < 0x90) || (first == 0xf4 && second >= 0x90)) {
        return 0;
    }
    return 4;
}

static void add_bytes(luaL_Buffer *output, const char *bytes, size_t length)
{
    if (length > JSON_LIMIT - output->n) {
        invalid(output->L, "json_too_large");
    }
    luaL_addlstring(output, bytes, length);
}

static void add_char(luaL_Buffer *output, char byte)
{
    add_bytes(output, &byte, 1);
}

static int dispose_output(lua_State *L)
{
    json_output *output = lua_touserdata(L, 1);
    free(output->bytes);
    output->bytes = NULL;
    return 0;
}

static void emit_bytes(json_output *output, const char *bytes, size_t length)
{
    if (length == 0) {
        return;
    }
    if (length > JSON_LIMIT - output->count) {
        invalid(output->L, "json_too_large");
    }
    const size_t needed = output->count + length;
    if (needed > output->capacity) {
        size_t capacity = output->capacity == 0 ? 256 : output->capacity;
        while (capacity < needed) {
            capacity *= 2;
        }
        char *larger = realloc(output->bytes, capacity);
        if (larger == NULL) {
            invalid(output->L, "no_memory");
        }
        output->bytes = larger;
        output->capacity = capacity;
    }
    memcpy(output->bytes + output->count, bytes, length);
    output->count = needed;
}

static void emit_char(json_output *output, char byte)
{
    emit_bytes(output, &byte, 1);
}

static void encode_string(json_output *output, const char *string, size_t length)
{
    static const char hex[] = "0123456789abcdef";
    emit_char(output, '"');
    for (size_t offset = 0; offset < length;) {
        const unsigned char byte = (unsigned char)string[offset];
        if (byte < 0x20) {
            const char escaped[] = {'\\', 'u', '0', '0', hex[byte >> 4], hex[byte & 15]};
            emit_bytes(output, escaped, sizeof(escaped));
            offset++;
        } else if (byte == '"' || byte == '\\') {
            emit_char(output, '\\');
            emit_char(output, (char)byte);
            offset++;
        } else {
            const size_t size = utf8_size((const unsigned char *)string + offset, length - offset);
            if (size == 0) {
                invalid(output->L, "invalid_utf8");
            }
            emit_bytes(output, string + offset, size);
            offset += size;
        }
    }
    emit_char(output, '"');
}

static bool is_array(lua_State *L, int table)
{
    if (lua_getmetatable(L, table) == 0) {
        return false;
    }
    lua_rawgetp(L, LUA_REGISTRYINDEX, &array_meta);
    const bool marked = lua_rawequal(L, -1, -2);
    lua_pop(L, 2);
    return marked;
}

void hj_json_mark_array(lua_State *L, int table)
{
    lua_rawgetp(L, LUA_REGISTRYINDEX, &array_meta);
    lua_setmetatable(L, table < 0 ? table - 1 : table);
}

static void encode_value(lua_State *L, json_output *output, int index, unsigned depth);

static void encode_table(lua_State *L, json_output *output, int table, unsigned depth)
{
    lua_Integer count = 0;
    lua_Integer greatest = 0;
    bool have_named_keys = false;
    const bool marked = is_array(L, table);
    lua_pushnil(L);
    while (lua_next(L, table) != 0) {
        if (lua_isinteger(L, -2) && lua_tointeger(L, -2) > 0) {
            const lua_Integer key = lua_tointeger(L, -2);
            if (key > greatest) {
                greatest = key;
            }
            count++;
        } else if (lua_type(L, -2) == LUA_TSTRING) {
            have_named_keys = true;
        } else {
            invalid(L, "invalid_json_table");
        }
        lua_pop(L, 1);
    }
    if (count != greatest || (have_named_keys && (marked || count != 0))) {
        invalid(L, "invalid_json_table");
    }
    if (marked || count != 0) {
        emit_char(output, '[');
        for (lua_Integer item = 1; item <= count; item++) {
            if (item > 1) {
                emit_char(output, ',');
            }
            lua_rawgeti(L, table, item);
            encode_value(L, output, -1, depth + 1);
            lua_pop(L, 1);
        }
        emit_char(output, ']');
        return;
    }
    emit_char(output, '{');
    bool first = true;
    lua_pushnil(L);
    while (lua_next(L, table) != 0) {
        if (!first) {
            emit_char(output, ',');
        }
        size_t length;
        const char *key = lua_tolstring(L, -2, &length);
        encode_string(output, key, length);
        emit_char(output, ':');
        encode_value(L, output, -1, depth + 1);
        lua_pop(L, 1);
        first = false;
    }
    emit_char(output, '}');
}

static void encode_value(lua_State *L, json_output *output, int index, unsigned depth)
{
    if (depth > JSON_DEPTH || !lua_checkstack(L, 8)) {
        invalid(L, "json_depth");
    }
    index = lua_absindex(L, index);
    size_t length;
    const char *text;
    switch (lua_type(L, index)) {
    case LUA_TNIL:
        emit_bytes(output, "null", 4);
        return;
    case LUA_TLIGHTUSERDATA:
        if (lua_touserdata(L, index) == &null_value) {
            emit_bytes(output, "null", 4);
            return;
        }
        break;
    case LUA_TBOOLEAN:
        if (lua_toboolean(L, index)) {
            emit_bytes(output, "true", 4);
        } else {
            emit_bytes(output, "false", 5);
        }
        return;
    case LUA_TNUMBER:
        if (!lua_isinteger(L, index) && !isfinite(lua_tonumber(L, index))) {
            break;
        }
        lua_pushvalue(L, index);
        text = lua_tolstring(L, -1, &length);
        emit_bytes(output, text, length);
        lua_pop(L, 1);
        return;
    case LUA_TSTRING:
        text = lua_tolstring(L, index, &length);
        encode_string(output, text, length);
        return;
    case LUA_TTABLE:
        encode_table(L, output, index, depth);
        return;
    default:
        break;
    }
    invalid(L, "invalid_json_value");
}

int hj_encode_json(lua_State *L)
{
    if (lua_gettop(L) == 0) {
        return invalid(L, "invalid_json_value");
    }
    json_output *output = lua_newuserdatauv(L, sizeof(*output), 0);
    *output = (json_output){.L = L};
    lua_rawgetp(L, LUA_REGISTRYINDEX, &output_meta);
    lua_setmetatable(L, -2);
    encode_value(L, output, 1, 0);
    lua_pushlstring(L, output->bytes, output->count);
    free(output->bytes);
    output->bytes = NULL;
    return 1;
}

static bool peek(const parser *input, unsigned char byte)
{
    return input->cursor < input->end && *input->cursor == byte;
}

static bool take(parser *input, unsigned char byte)
{
    if (!peek(input, byte)) {
        return false;
    }
    input->cursor++;
    return true;
}

static void whitespace(parser *input)
{
    while (input->cursor < input->end) {
        const unsigned char byte = *input->cursor;
        if (byte != ' ' && byte != '\n' && byte != '\r' && byte != '\t') {
            break;
        }
        input->cursor++;
    }
}

static bool hex4(parser *input, uint32_t *code)
{
    if (input->end - input->cursor < 4) {
        return false;
    }
    *code = 0;
    for (int index = 0; index < 4; index++) {
        const unsigned char byte = *input->cursor++;
        unsigned digit;
        if (byte >= '0' && byte <= '9') {
            digit = (unsigned)(byte - '0');
        } else if (byte >= 'a' && byte <= 'f') {
            digit = (unsigned)(byte - 'a') + 10u;
        } else if (byte >= 'A' && byte <= 'F') {
            digit = (unsigned)(byte - 'A') + 10u;
        } else {
            return false;
        }
        *code = *code * 16u + digit;
    }
    return true;
}

static void add_unicode(luaL_Buffer *output, uint32_t code)
{
    if (code <= 0x7f) {
        add_char(output, (char)code);
    } else if (code <= 0x7ff) {
        add_char(output, (char)(0xc0u | (code >> 6)));
        add_char(output, (char)(0x80u | (code & 0x3fu)));
    } else if (code <= 0xffff) {
        add_char(output, (char)(0xe0u | (code >> 12)));
        add_char(output, (char)(0x80u | ((code >> 6) & 0x3fu)));
        add_char(output, (char)(0x80u | (code & 0x3fu)));
    } else {
        add_char(output, (char)(0xf0u | (code >> 18)));
        add_char(output, (char)(0x80u | ((code >> 12) & 0x3fu)));
        add_char(output, (char)(0x80u | ((code >> 6) & 0x3fu)));
        add_char(output, (char)(0x80u | (code & 0x3fu)));
    }
}

static bool escape_character(parser *input, luaL_Buffer *output)
{
    if (input->cursor == input->end) {
        return false;
    }
    const unsigned char byte = *input->cursor++;
    switch (byte) {
    case '"':
    case '\\':
    case '/': add_char(output, (char)byte); return true;
    case 'b': add_char(output, '\b'); return true;
    case 'f': add_char(output, '\f'); return true;
    case 'n': add_char(output, '\n'); return true;
    case 'r': add_char(output, '\r'); return true;
    case 't': add_char(output, '\t'); return true;
    case 'u': {
        uint32_t code;
        if (!hex4(input, &code)) {
            return false;
        }
        if (code >= 0xd800 && code <= 0xdbff) {
            uint32_t low;
            if (!take(input, '\\') || !take(input, 'u') || !hex4(input, &low) || low < 0xdc00 || low > 0xdfff) {
                return false;
            }
            code = 0x10000u + ((code - 0xd800u) << 10) + (low - 0xdc00u);
        } else if (code >= 0xdc00 && code <= 0xdfff) {
            return false;
        }
        add_unicode(output, code);
        return true;
    }
    default:
        return false;
    }
}

static bool parse_string(parser *input)
{
    if (!take(input, '"')) {
        return false;
    }
    luaL_Buffer output;
    luaL_buffinit(input->L, &output);
    while (input->cursor < input->end) {
        if (take(input, '"')) {
            luaL_pushresult(&output);
            return true;
        }
        if (take(input, '\\')) {
            if (!escape_character(input, &output)) {
                return false;
            }
            continue;
        }
        const size_t size = utf8_size(input->cursor, (size_t)(input->end - input->cursor));
        if (size == 0 || *input->cursor < 0x20) {
            return false;
        }
        add_bytes(&output, (const char *)input->cursor, size);
        input->cursor += size;
    }
    return false;
}

static bool digits(parser *input)
{
    const unsigned char *start = input->cursor;
    while (input->cursor < input->end && *input->cursor >= '0' && *input->cursor <= '9') {
        input->cursor++;
    }
    return input->cursor != start;
}

static bool parse_number(parser *input)
{
    const unsigned char *start = input->cursor;
    take(input, '-');
    if (!take(input, '0') && !digits(input)) {
        return false;
    }
    if (take(input, '.') && !digits(input)) {
        return false;
    }
    if (take(input, 'e') || take(input, 'E')) {
        if (!take(input, '+')) {
            take(input, '-');
        }
        if (!digits(input)) {
            return false;
        }
    }
    lua_State *L = input->L;
    lua_pushlstring(L, (const char *)start, (size_t)(input->cursor - start));
    if (lua_stringtonumber(L, lua_tostring(L, -1)) == 0 || !isfinite(lua_tonumber(L, -1))) {
        return false;
    }
    lua_remove(L, -2);
    return true;
}

static bool literal(parser *input, const char *text, size_t length)
{
    if ((size_t)(input->end - input->cursor) < length || memcmp(input->cursor, text, length) != 0) {
        return false;
    }
    input->cursor += length;
    return true;
}

static bool parse_value(parser *input, unsigned depth);

static bool parse_table(parser *input, unsigned depth, bool array)
{
    lua_State *L = input->L;
    const unsigned char close = array ? ']' : '}';
    lua_newtable(L);
    const int table = lua_gettop(L);
    if (array) {
        hj_json_mark_array(L, table);
    }
    whitespace(input);
    if (take(input, close)) {
        return true;
    }
    lua_Integer index = 1;
    do {
        whitespace(input);
        if (!array) {
            if (!parse_string(input)) {
                return false;
            }
            lua_pushvalue(L, -1);
            lua_rawget(L, table);
            if (!lua_isnil(L, -1)) {
                return false;
            }
            lua_pop(L, 1);
            whitespace(input);
            if (!take(input, ':')) {
                return false;
            }
        }
        if (!parse_value(input, depth + 1)) {
            return false;
        }
        if (array) {
            lua_rawseti(L, table, index++);
        } else {
            lua_rawset(L, table);
        }
        whitespace(input);
    } while (take(input, ','));
    return take(input, close);
}

static bool parse_value(parser *input, unsigned depth)
{
    lua_State *L = input->L;
    whitespace(input);
    if (depth > JSON_DEPTH || input->cursor == input->end || !lua_checkstack(L, 8)) {
        return false;
    }
    if (take(input, '[')) {
        return parse_table(input, depth, true);
    }
    if (take(input, '{')) {
        return parse_table(input, depth, false);
    }
    if (peek(input, '"')) {
        return parse_string(input);
    }
    if (literal(input, "null", 4)) {
        lua_pushlightuserdata(L, &null_value);
        return true;
    }
    if (literal(input, "true", 4)) {
        lua_pushboolean(L, 1);
        return true;
    }
    if (literal(input, "false", 5)) {
        lua_pushboolean(L, 0);
        return true;
    }
    return parse_number(input);
}

static int decode_json(lua_State *L)
{
    if (lua_type(L, 1) != LUA_TSTRING) {
        return invalid(L, "invalid_json");
    }
    size_t length;
    const unsigned char *text = (const unsigned char *)lua_tolstring(L, 1, &length);
    if (length > JSON_LIMIT) {
        return invalid(L, "json_too_large");
    }
    parser input = {.L = L, .cursor = text, .end = text + length};
    if (!parse_value(&input, 0)) {
        return invalid(L, "invalid_json");
    }
    whitespace(&input);
    return input.cursor == input.end ? 1 : invalid(L, "invalid_json");
}

static int new_array(lua_State *L)
{
    if (lua_isnoneornil(L, 1)) {
        lua_settop(L, 0);
        lua_newtable(L);
    } else if (!lua_istable(L, 1)) {
        return invalid(L, "invalid_json_table");
    }
    lua_settop(L, 1);
    hj_json_mark_array(L, 1);
    return 1;
}

void hj_register_json(lua_State *L)
{
    lua_newtable(L);
    lua_pushboolean(L, 0);
    lua_setfield(L, -2, "__metatable");
    lua_rawsetp(L, LUA_REGISTRYINDEX, &array_meta);
    lua_newtable(L);
    lua_pushcfunction(L, dispose_output);
    lua_setfield(L, -2, "__gc");
    lua_rawsetp(L, LUA_REGISTRYINDEX, &output_meta);
    lua_pushcfunction(L, hj_encode_json);
    lua_setfield(L, -2, "json");
    lua_pushcfunction(L, decode_json);
    lua_setfield(L, -2, "decode");
    lua_pushcfunction(L, new_array);
    lua_setfield(L, -2, "array");
    lua_pushlightuserdata(L, &null_value);
    lua_setfield(L, -2, "null");
}
