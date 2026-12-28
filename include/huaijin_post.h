#ifndef HUAIJIN_POST_H
#define HUAIJIN_POST_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Opaque, case-sensitive tokens: 1–127 ASCII alphanumerics, '.', '_', ':', '-';
   the first byte must be an ASCII alphanumeric. */
#define HJ_POST_TOKEN_CAP 128

typedef struct {
    char platform[HJ_POST_TOKEN_CAP];
    char account[HJ_POST_TOKEN_CAP];
    char host[HJ_POST_TOKEN_CAP];
} hj_post_scope;

typedef struct {
    hj_post_scope scope;
    char thread_id[HJ_POST_TOKEN_CAP];
} hj_post_address;

typedef enum {
    HJ_POST_OK = 0,
    HJ_POST_INVALID,
    HJ_POST_UNTRUSTED,
    HJ_POST_UNKNOWN_THREAD,
    HJ_POST_PENDING,
    HJ_POST_NOT_OWNER,
    HJ_POST_TASK_DENIED,
    HJ_POST_CONFLICT,
    HJ_POST_STALE_GENERATION,
    HJ_POST_GENERATION_EXHAUSTED,
    HJ_POST_NO_MEMORY
} hj_post_result;

typedef enum {
    HJ_POST_OBSERVE,
    HJ_POST_GRANT,
    HJ_POST_HANDOFF,
    HJ_POST_EXECUTE
} hj_post_event_kind;

typedef struct {
    hj_post_event_kind kind;
    hj_post_address thread;
    char role[HJ_POST_TOKEN_CAP];
    char task[HJ_POST_TOKEN_CAP];
    uintmax_t generation;
    char source[HJ_POST_TOKEN_CAP];
} hj_post_event;

typedef struct {
    char role[HJ_POST_TOKEN_CAP];
    char task[HJ_POST_TOKEN_CAP];
    hj_post_address holder;
    uintmax_t generation;
    char source[HJ_POST_TOKEN_CAP];
} hj_post_assignment;

typedef struct {
    hj_post_event event;
    hj_post_result result;
    uintmax_t applied_generation;
} hj_post_audit;

typedef struct hj_post_registry hj_post_registry;

/* The integration verifies the whole event and its evidence. A source label
   alone grants no authority. The callback must not mutate or reenter registry. */
typedef bool (*hj_post_verify)(const hj_post_event *event, const void *evidence, void *context);

/* Registry state and audit records live in memory. Serialize access externally
   when sharing a registry between execution threads. */
hj_post_registry *hj_post_create(hj_post_verify verify, void *context);
void hj_post_destroy(hj_post_registry *registry);

bool hj_post_token_valid(const char *token);
const char *hj_post_result_name(hj_post_result result);

/* Discovery creates a pending record. Only an authorized observation makes
   its exact address routable. Discovery never changes an existing record. */
hj_post_result hj_post_discover(hj_post_registry *registry, const hj_post_address *address);
hj_post_result hj_post_route(const hj_post_registry *registry, const hj_post_address *target,
                             hj_post_address *destination);

/* One active holder per role and one active role per thread in each registry.
   GRANT creates generation 1 (input generation 0); HANDOFF checks the current
   generation and increments it; EXECUTE checks holder, generation, and task.
   An empty task in a grant authorizes the unnamed action only. OBSERVE and
   HANDOFF carry empty tasks, and HANDOFF retains the current task.
   OBSERVE requires an empty role and generation 0. */
hj_post_result hj_post_apply(hj_post_registry *registry, const hj_post_event *event,
                             const void *evidence);
hj_post_result hj_post_assignment_for(const hj_post_registry *registry, const hj_post_address *thread,
                                      hj_post_assignment *assignment);

/* A valid role without an active assignment is pending authorization. */
hj_post_result hj_post_role_assignment(const hj_post_registry *registry, const char *role,
                                       hj_post_assignment *assignment);

/* History is append-only for this registry lifetime and indexed from zero. */
size_t hj_post_audit_count(const hj_post_registry *registry);
bool hj_post_audit_at(const hj_post_registry *registry, size_t index, hj_post_audit *record);

#endif
