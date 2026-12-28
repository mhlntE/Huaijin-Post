#include "huaijin_post.h"

#include <stdlib.h>
#include <string.h>

typedef struct {
    hj_post_address address;
    bool trusted;
} thread_entry;

struct hj_post_registry {
    hj_post_verify verify;
    void *context;
    thread_entry *threads;
    size_t thread_count;
    size_t thread_capacity;
    hj_post_assignment *assignments;
    size_t assignment_count;
    size_t assignment_capacity;
    hj_post_audit *audit;
    size_t audit_count;
    size_t audit_capacity;
};

hj_post_registry *hj_post_create(hj_post_verify verify, void *context)
{
    if (verify == NULL) {
        return NULL;
    }
    hj_post_registry *registry = malloc(sizeof(*registry));
    if (registry != NULL) {
        *registry = (hj_post_registry){.verify = verify, .context = context};
    }
    return registry;
}

void hj_post_destroy(hj_post_registry *registry)
{
    if (registry != NULL) {
        free(registry->threads);
        free(registry->assignments);
        free(registry->audit);
        free(registry);
    }
}

static bool alphanumeric(unsigned char byte)
{
    return (byte >= 'A' && byte <= 'Z') || (byte >= 'a' && byte <= 'z') ||
           (byte >= '0' && byte <= '9');
}

bool hj_post_token_valid(const char *token)
{
    if (token == NULL || !alphanumeric((unsigned char)token[0])) {
        return false;
    }
    for (size_t offset = 1; offset < HJ_POST_TOKEN_CAP; offset++) {
        const unsigned char byte = (unsigned char)token[offset];
        if (byte == '\0') {
            return true;
        }
        if (!alphanumeric(byte) && byte != '-' && byte != '_' && byte != '.' && byte != ':') {
            return false;
        }
    }
    return false;
}

const char *hj_post_result_name(hj_post_result result)
{
    switch (result) {
    case HJ_POST_OK: return "ok";
    case HJ_POST_INVALID: return "invalid";
    case HJ_POST_UNTRUSTED: return "untrusted";
    case HJ_POST_UNKNOWN_THREAD: return "unknown_thread";
    case HJ_POST_PENDING: return "pending_authorization";
    case HJ_POST_NOT_OWNER: return "not_owner";
    case HJ_POST_TASK_DENIED: return "task_denied";
    case HJ_POST_CONFLICT: return "conflict";
    case HJ_POST_STALE_GENERATION: return "stale_generation";
    case HJ_POST_GENERATION_EXHAUSTED: return "generation_exhausted";
    case HJ_POST_NO_MEMORY: return "no_memory";
    }
    return "invalid";
}

static bool address_valid(const hj_post_address *address)
{
    return address != NULL &&
           hj_post_token_valid(address->scope.platform) &&
           hj_post_token_valid(address->scope.account) &&
           hj_post_token_valid(address->scope.host) &&
           hj_post_token_valid(address->thread_id);
}

static bool same_address(const hj_post_address *left, const hj_post_address *right)
{
    return strcmp(left->scope.platform, right->scope.platform) == 0 &&
           strcmp(left->scope.account, right->scope.account) == 0 &&
           strcmp(left->scope.host, right->scope.host) == 0 &&
           strcmp(left->thread_id, right->thread_id) == 0;
}

static size_t thread_index(const hj_post_registry *registry, const hj_post_address *address)
{
    for (size_t index = 0; index < registry->thread_count; index++) {
        if (same_address(&registry->threads[index].address, address)) {
            return index;
        }
    }
    return registry->thread_count;
}

static size_t role_index(const hj_post_registry *registry, const char *role)
{
    for (size_t index = 0; index < registry->assignment_count; index++) {
        if (strcmp(registry->assignments[index].role, role) == 0) {
            return index;
        }
    }
    return registry->assignment_count;
}

static size_t holder_index(const hj_post_registry *registry, const hj_post_address *address)
{
    for (size_t index = 0; index < registry->assignment_count; index++) {
        if (same_address(&registry->assignments[index].holder, address)) {
            return index;
        }
    }
    return registry->assignment_count;
}

static void *reserve_append(void *entries, size_t *capacity, size_t count, size_t entry_size)
{
    if (count < *capacity) {
        return entries;
    }
    const size_t limit = SIZE_MAX / entry_size;
    if (count >= limit) {
        return NULL;
    }
    size_t expanded = *capacity <= limit / 2 ? *capacity * 2 : limit;
    if (expanded == 0) {
        expanded = limit < 4 ? limit : 4;
    }
    void *larger = realloc(entries, expanded * entry_size);
    if (larger != NULL) {
        *capacity = expanded;
    }
    return larger;
}

hj_post_result hj_post_discover(hj_post_registry *registry, const hj_post_address *address)
{
    if (registry == NULL || !address_valid(address)) {
        return HJ_POST_INVALID;
    }
    if (thread_index(registry, address) < registry->thread_count) {
        return HJ_POST_OK;
    }
    thread_entry *threads = reserve_append(registry->threads, &registry->thread_capacity,
                                           registry->thread_count, sizeof(*threads));
    if (threads == NULL) {
        return HJ_POST_NO_MEMORY;
    }
    registry->threads = threads;
    registry->threads[registry->thread_count++] = (thread_entry){.address = *address};
    return HJ_POST_OK;
}

static hj_post_result thread_status(const hj_post_registry *registry, size_t index)
{
    if (index == registry->thread_count) {
        return HJ_POST_UNKNOWN_THREAD;
    }
    return registry->threads[index].trusted ? HJ_POST_OK : HJ_POST_UNTRUSTED;
}

hj_post_result hj_post_route(const hj_post_registry *registry, const hj_post_address *target,
                             hj_post_address *destination)
{
    if (registry == NULL || destination == NULL || !address_valid(target)) {
        return HJ_POST_INVALID;
    }
    const size_t index = thread_index(registry, target);
    const hj_post_result status = thread_status(registry, index);
    if (status == HJ_POST_OK) {
        *destination = registry->threads[index].address;
    }
    return status;
}

hj_post_result hj_post_assignment_for(const hj_post_registry *registry, const hj_post_address *thread,
                                      hj_post_assignment *assignment)
{
    if (registry == NULL || assignment == NULL || !address_valid(thread)) {
        return HJ_POST_INVALID;
    }
    if (thread_index(registry, thread) == registry->thread_count) {
        return HJ_POST_UNKNOWN_THREAD;
    }
    const size_t index = holder_index(registry, thread);
    if (index == registry->assignment_count) {
        return HJ_POST_PENDING;
    }
    *assignment = registry->assignments[index];
    return HJ_POST_OK;
}

hj_post_result hj_post_role_assignment(const hj_post_registry *registry, const char *role,
                                       hj_post_assignment *assignment)
{
    if (registry == NULL || assignment == NULL || !hj_post_token_valid(role)) {
        return HJ_POST_INVALID;
    }
    const size_t index = role_index(registry, role);
    if (index == registry->assignment_count) {
        return HJ_POST_PENDING;
    }
    *assignment = registry->assignments[index];
    return HJ_POST_OK;
}

size_t hj_post_audit_count(const hj_post_registry *registry)
{
    return registry == NULL ? 0 : registry->audit_count;
}

bool hj_post_audit_at(const hj_post_registry *registry, size_t index, hj_post_audit *record)
{
    if (registry == NULL || index >= registry->audit_count || record == NULL) {
        return false;
    }
    *record = registry->audit[index];
    return true;
}

static bool reserve_audit(hj_post_registry *registry)
{
    hj_post_audit *audit = reserve_append(registry->audit, &registry->audit_capacity,
                                          registry->audit_count, sizeof(*audit));
    if (audit == NULL) {
        return false;
    }
    registry->audit = audit;
    return true;
}

static hj_post_result audit_result(hj_post_registry *registry, const hj_post_event *event,
                                   hj_post_result result, uintmax_t generation)
{
    registry->audit[registry->audit_count++] = (hj_post_audit){
        .event = *event, .result = result, .applied_generation = generation
    };
    return result;
}

static hj_post_result observe(hj_post_registry *registry, const hj_post_event *event)
{
    size_t index = thread_index(registry, &event->thread);
    if (index < registry->thread_count && registry->threads[index].trusted) {
        return HJ_POST_OK;
    }
    if (!reserve_audit(registry)) {
        return HJ_POST_NO_MEMORY;
    }
    const hj_post_result discovered = hj_post_discover(registry, &event->thread);
    if (discovered != HJ_POST_OK) {
        return discovered;
    }
    registry->threads[index].trusted = true;
    return audit_result(registry, event, HJ_POST_OK, 0);
}

static hj_post_result grant(hj_post_registry *registry, const hj_post_event *event)
{
    if (role_index(registry, event->role) != registry->assignment_count ||
        holder_index(registry, &event->thread) != registry->assignment_count) {
        return HJ_POST_CONFLICT;
    }
    if (!reserve_audit(registry)) {
        return HJ_POST_NO_MEMORY;
    }
    hj_post_assignment *assignments = reserve_append(registry->assignments, &registry->assignment_capacity,
                                                     registry->assignment_count, sizeof(*assignments));
    if (assignments == NULL) {
        return HJ_POST_NO_MEMORY;
    }
    registry->assignments = assignments;
    hj_post_assignment *assignment = &assignments[registry->assignment_count++];
    *assignment = (hj_post_assignment){.holder = event->thread, .generation = 1};
    memcpy(assignment->role, event->role, strlen(event->role) + 1);
    memcpy(assignment->task, event->task, strlen(event->task) + 1);
    memcpy(assignment->source, event->source, strlen(event->source) + 1);
    return audit_result(registry, event, HJ_POST_OK, assignment->generation);
}

static hj_post_result use_assignment(hj_post_registry *registry, const hj_post_event *event)
{
    const size_t index = role_index(registry, event->role);
    if (index == registry->assignment_count) {
        return HJ_POST_NOT_OWNER;
    }
    hj_post_assignment *assignment = &registry->assignments[index];
    if (!reserve_audit(registry)) {
        return HJ_POST_NO_MEMORY;
    }
    if (event->generation != assignment->generation) {
        return audit_result(registry, event, HJ_POST_STALE_GENERATION, assignment->generation);
    }
    if (event->kind == HJ_POST_EXECUTE) {
        if (!same_address(&assignment->holder, &event->thread)) {
            return audit_result(registry, event, HJ_POST_NOT_OWNER, assignment->generation);
        }
        const hj_post_result result = strcmp(assignment->task, event->task) == 0 ?
                                      HJ_POST_OK : HJ_POST_TASK_DENIED;
        return audit_result(registry, event, result, assignment->generation);
    }
    if (holder_index(registry, &event->thread) != registry->assignment_count) {
        return HJ_POST_CONFLICT;
    }
    if (assignment->generation == UINTMAX_MAX) {
        return HJ_POST_GENERATION_EXHAUSTED;
    }
    assignment->holder = event->thread;
    assignment->generation++;
    memset(assignment->source, 0, sizeof(assignment->source));
    memcpy(assignment->source, event->source, strlen(event->source) + 1);
    return audit_result(registry, event, HJ_POST_OK, assignment->generation);
}

static bool event_valid(const hj_post_event *event)
{
    if (event == NULL || !address_valid(&event->thread) || !hj_post_token_valid(event->source)) {
        return false;
    }
    switch (event->kind) {
    case HJ_POST_OBSERVE:
        return event->role[0] == '\0' && event->task[0] == '\0' && event->generation == 0;
    case HJ_POST_GRANT:
        return hj_post_token_valid(event->role) && event->generation == 0 &&
               (event->task[0] == '\0' || hj_post_token_valid(event->task));
    case HJ_POST_HANDOFF:
        return hj_post_token_valid(event->role) && event->task[0] == '\0' && event->generation > 0;
    case HJ_POST_EXECUTE:
        return hj_post_token_valid(event->role) && event->generation > 0 &&
               (event->task[0] == '\0' || hj_post_token_valid(event->task));
    }
    return false;
}

hj_post_result hj_post_apply(hj_post_registry *registry, const hj_post_event *event, const void *evidence)
{
    if (registry == NULL || !event_valid(event)) {
        return HJ_POST_INVALID;
    }
    if (evidence == NULL || !registry->verify(event, evidence, registry->context)) {
        return HJ_POST_UNTRUSTED;
    }
    if (event->kind == HJ_POST_OBSERVE) {
        return observe(registry, event);
    }
    const hj_post_result status = thread_status(registry, thread_index(registry, &event->thread));
    if (status != HJ_POST_OK) {
        return status;
    }
    if (event->kind == HJ_POST_GRANT) {
        return grant(registry, event);
    }
    return use_assignment(registry, event);
}
