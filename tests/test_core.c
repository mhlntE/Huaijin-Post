#include "huaijin_post.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(condition)                                                                            \
    do {                                                                                            \
        if (!(condition)) {                                                                         \
            fprintf(stderr, "ASSERTION FAILED at line %d: %s\n", __LINE__, #condition);             \
            exit(EXIT_FAILURE);                                                                     \
        }                                                                                           \
    } while (false)

#define RESULT(expression, expected)                                                                \
    do {                                                                                            \
        const hj_post_result actual_result = (expression);                                          \
        if (actual_result != (expected)) {                                                           \
            fprintf(stderr, "RESULT FAILED: %s\nexpected %s, actual %s\n", #expression,            \
                    hj_post_result_name(expected), hj_post_result_name(actual_result));              \
            exit(EXIT_FAILURE);                                                                     \
        }                                                                                           \
    } while (false)

static const hj_post_address workshop = {
    .scope = {"platform-a", "example-account-a", "host-a"}, .thread_id = "example-thread-a"
};
static const hj_post_address other = {
    .scope = {"platform-a", "example-account-a", "host-a"}, .thread_id = "example-thread-b"
};

static bool same_address(const hj_post_address *first, const hj_post_address *second)
{
    return strcmp(first->scope.platform, second->scope.platform) == 0 &&
           strcmp(first->scope.account, second->scope.account) == 0 &&
           strcmp(first->scope.host, second->scope.host) == 0 &&
           strcmp(first->thread_id, second->thread_id) == 0;
}

static bool approved(const hj_post_event *event, const void *evidence, void *context)
{
    const hj_post_event *authorized = evidence;
    return context == NULL && authorized != NULL &&
           event->kind == authorized->kind &&
           event->generation == authorized->generation &&
           same_address(&event->thread, &authorized->thread) &&
           strcmp(event->role, authorized->role) == 0 &&
           strcmp(event->task, authorized->task) == 0 &&
           strcmp(event->source, authorized->source) == 0;
}

static hj_post_event event_for(hj_post_event_kind kind, hj_post_address thread,
                               const char *role, uintmax_t generation, const char *source)
{
    hj_post_event event = {.kind = kind, .thread = thread, .generation = generation};
    snprintf(event.role, sizeof(event.role), "%s", role);
    snprintf(event.source, sizeof(event.source), "%s", source);
    return event;
}

static hj_post_result apply(hj_post_registry *registry, hj_post_event_kind kind,
                            hj_post_address thread, const char *role, uintmax_t generation,
                            const char *source)
{
    const hj_post_event event = event_for(kind, thread, role, generation, source);
    const hj_post_event receipt = event;
    return hj_post_apply(registry, &event, &receipt);
}

static hj_post_registry *fresh_registry(void)
{
    hj_post_registry *registry = hj_post_create(approved, NULL);
    CHECK(registry != NULL);
    return registry;
}

static void routing(void)
{
    hj_post_registry *registry = fresh_registry();
    hj_post_address candidates[10];
    hj_post_address destination;
    for (size_t index = 0; index < 10; index++) {
        candidates[index] = workshop;
        if (index > 3) {
            snprintf(candidates[index].thread_id, HJ_POST_TOKEN_CAP, "thread-%zu", index);
        }
        char source[HJ_POST_TOKEN_CAP];
        snprintf(source, sizeof(source), "host-source-%zu", index);
        if (index == 1) {
            snprintf(candidates[index].scope.platform, HJ_POST_TOKEN_CAP, "platform-b");
        }
        if (index == 2) {
            snprintf(candidates[index].scope.account, HJ_POST_TOKEN_CAP, "example-account-b");
        }
        if (index == 3) {
            snprintf(candidates[index].scope.host, HJ_POST_TOKEN_CAP, "host-b");
        }
        RESULT(apply(registry, HJ_POST_OBSERVE, candidates[index], "", 0, source), HJ_POST_OK);
    }
    for (size_t index = 0; index < 10; index++) {
        RESULT(hj_post_route(registry, &candidates[index], &destination), HJ_POST_OK);
        for (size_t comparison = 0; comparison < 10; comparison++) {
            CHECK(same_address(&destination, &candidates[comparison]) == (index == comparison));
        }
    }
    hj_post_address wrong = candidates[2];
    snprintf(wrong.scope.host, HJ_POST_TOKEN_CAP, "%s", candidates[3].scope.host);
    RESULT(hj_post_route(registry, &wrong, &destination), HJ_POST_UNKNOWN_THREAD);
    wrong.scope.host[0] = '\0';
    RESULT(hj_post_route(registry, &wrong, &destination), HJ_POST_INVALID);

    RESULT(hj_post_discover(registry, &other), HJ_POST_OK);
    RESULT(hj_post_route(registry, &other, &destination), HJ_POST_UNTRUSTED);
    const hj_post_event observation = event_for(HJ_POST_OBSERVE, other, "", 0, "host-source-0");
    RESULT(hj_post_apply(registry, &observation, NULL), HJ_POST_UNTRUSTED);
    RESULT(hj_post_route(registry, &other, &destination), HJ_POST_UNTRUSTED);
    hj_post_destroy(registry);
}

static void fork_behavior(void)
{
    hj_post_registry *registry = fresh_registry();
    RESULT(apply(registry, HJ_POST_OBSERVE, workshop, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_OBSERVE, other, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_GRANT, workshop, "dispatcher", 0, "engineering-dispatch"), HJ_POST_OK);
    hj_post_assignment assignment;
    RESULT(hj_post_assignment_for(registry, &other, &assignment), HJ_POST_PENDING);
    RESULT(apply(registry, HJ_POST_EXECUTE, other, "dispatcher", 1, "fork-execution"), HJ_POST_NOT_OWNER);
    RESULT(apply(registry, HJ_POST_EXECUTE, workshop, "dispatcher", 1, "owner-execution"), HJ_POST_OK);

    RESULT(apply(registry, HJ_POST_GRANT, other, "copy-independent", 0, "separate-authorization"), HJ_POST_OK);
    RESULT(hj_post_assignment_for(registry, &other, &assignment), HJ_POST_OK);
    CHECK(strcmp(assignment.role, "copy-independent") == 0);
    RESULT(hj_post_assignment_for(registry, &workshop, &assignment), HJ_POST_OK);
    CHECK(strcmp(assignment.role, "dispatcher") == 0);
    hj_post_destroy(registry);
}

static void manual_behavior(void)
{
    hj_post_registry *registry = fresh_registry();
    hj_post_assignment assignment;
    RESULT(hj_post_discover(registry, &workshop), HJ_POST_OK);
    RESULT(hj_post_assignment_for(registry, &workshop, &assignment), HJ_POST_PENDING);
    RESULT(apply(registry, HJ_POST_GRANT, workshop, "dispatcher", 0, "engineering-dispatch"), HJ_POST_UNTRUSTED);
    RESULT(apply(registry, HJ_POST_OBSERVE, workshop, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(hj_post_assignment_for(registry, &workshop, &assignment), HJ_POST_PENDING);

    const hj_post_event self_claim = event_for(HJ_POST_GRANT, workshop, "dispatcher", 0, "engineering-dispatch");
    RESULT(hj_post_apply(registry, &self_claim, NULL), HJ_POST_UNTRUSTED);
    const hj_post_event different_receipt = event_for(HJ_POST_GRANT, other, "dispatcher", 0, "engineering-dispatch");
    RESULT(hj_post_apply(registry, &self_claim, &different_receipt), HJ_POST_UNTRUSTED);
    RESULT(hj_post_assignment_for(registry, &workshop, &assignment), HJ_POST_PENDING);

    RESULT(apply(registry, HJ_POST_GRANT, workshop, "dispatcher", 0, "engineering-dispatch"), HJ_POST_OK);
    RESULT(hj_post_discover(registry, &workshop), HJ_POST_OK);
    RESULT(hj_post_assignment_for(registry, &workshop, &assignment), HJ_POST_OK);
    CHECK(strcmp(assignment.source, "engineering-dispatch") == 0);
    CHECK(same_address(&assignment.holder, &workshop));
    CHECK(assignment.generation == 1);
    hj_post_destroy(registry);
}

static void handoff_behavior(void)
{
    hj_post_registry *registry = fresh_registry();
    hj_post_address replacement = other;
    snprintf(replacement.scope.host, HJ_POST_TOKEN_CAP, "other-host");
    RESULT(apply(registry, HJ_POST_OBSERVE, workshop, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_OBSERVE, replacement, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_GRANT, workshop, "dispatcher", 0, "engineering-dispatch"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_EXECUTE, workshop, "dispatcher", 1, "before-handoff"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_HANDOFF, workshop, "dispatcher", 1, "handoff"), HJ_POST_CONFLICT);

    RESULT(apply(registry, HJ_POST_HANDOFF, replacement, "dispatcher", 1, "handoff"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_EXECUTE, workshop, "dispatcher", 1, "old-execution"), HJ_POST_STALE_GENERATION);
    RESULT(apply(registry, HJ_POST_EXECUTE, workshop, "dispatcher", 2, "wrong-owner"), HJ_POST_NOT_OWNER);
    RESULT(apply(registry, HJ_POST_EXECUTE, replacement, "dispatcher", 1, "old-generation"), HJ_POST_STALE_GENERATION);
    RESULT(apply(registry, HJ_POST_EXECUTE, replacement, "dispatcher", 2, "new-execution"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_HANDOFF, workshop, "dispatcher", 1, "replayed-handoff"), HJ_POST_STALE_GENERATION);

    hj_post_assignment assignment;
    RESULT(hj_post_assignment_for(registry, &workshop, &assignment), HJ_POST_PENDING);
    RESULT(hj_post_assignment_for(registry, &replacement, &assignment), HJ_POST_OK);
    CHECK(assignment.generation == 2);
    CHECK(strcmp(assignment.source, "handoff") == 0);

    bool historical = false;
    bool rejected_old = false;
    for (size_t index = 0; index < hj_post_audit_count(registry); index++) {
        hj_post_audit record;
        CHECK(hj_post_audit_at(registry, index, &record));
        if (strcmp(record.event.source, "before-handoff") == 0) {
            historical = record.event.kind == HJ_POST_EXECUTE && record.result == HJ_POST_OK &&
                         record.applied_generation == 1 && same_address(&record.event.thread, &workshop);
        }
        if (strcmp(record.event.source, "old-execution") == 0) {
            rejected_old = record.event.kind == HJ_POST_EXECUTE && record.result == HJ_POST_STALE_GENERATION &&
                           record.event.generation == 1 && record.applied_generation == 2;
        }
    }
    CHECK(historical);
    CHECK(rejected_old);
    hj_post_destroy(registry);
}

static void task_behavior(void)
{
    hj_post_registry *registry = fresh_registry();
    RESULT(apply(registry, HJ_POST_OBSERVE, workshop, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_OBSERVE, other, "", 0, "host-observation"), HJ_POST_OK);

    hj_post_assignment assignment;
    RESULT(hj_post_role_assignment(registry, "dispatcher", &assignment), HJ_POST_PENDING);
    hj_post_event grant = event_for(HJ_POST_GRANT, workshop, "dispatcher", 0, "task-grant");
    snprintf(grant.task, sizeof(grant.task), "route-task");
    RESULT(hj_post_apply(registry, &grant, &grant), HJ_POST_OK);
    RESULT(hj_post_role_assignment(registry, "dispatcher", &assignment), HJ_POST_OK);
    CHECK(assignment.generation == 1 && same_address(&assignment.holder, &workshop));

    hj_post_event operation = event_for(HJ_POST_EXECUTE, workshop, "dispatcher", 1, "task-attempt");
    snprintf(operation.task, sizeof(operation.task), "other-task");
    RESULT(hj_post_apply(registry, &operation, &operation), HJ_POST_TASK_DENIED);
    snprintf(operation.task, sizeof(operation.task), "route-task");
    RESULT(hj_post_apply(registry, &operation, &operation), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_HANDOFF, other, "dispatcher", 1, "handoff"), HJ_POST_OK);
    RESULT(hj_post_apply(registry, &operation, &operation), HJ_POST_STALE_GENERATION);

    RESULT(hj_post_role_assignment(registry, "dispatcher", &assignment), HJ_POST_OK);
    CHECK(assignment.generation == 2 && same_address(&assignment.holder, &other));
    CHECK(strcmp(assignment.task, "route-task") == 0);
    operation.thread = other;
    operation.generation = 2;
    RESULT(hj_post_apply(registry, &operation, &operation), HJ_POST_OK);
    operation.task[0] = '\0';
    RESULT(hj_post_apply(registry, &operation, &operation), HJ_POST_TASK_DENIED);
    hj_post_destroy(registry);
}

static uint32_t next_random(uint32_t *state)
{
    const uint32_t number = *state;
    *state ^= *state << 13;
    *state ^= *state >> 17;
    *state ^= *state << 5;
    return number;
}

static void edges(void)
{
    hj_post_registry *registry = fresh_registry();
    char maximum[HJ_POST_TOKEN_CAP];
    memset(maximum, 'a', sizeof(maximum));
    CHECK(!hj_post_token_valid(maximum));
    maximum[sizeof(maximum) - 1] = '\0';
    CHECK(hj_post_token_valid(maximum));
    CHECK(!hj_post_token_valid(NULL));
    CHECK(!hj_post_token_valid(""));
    CHECK(!hj_post_token_valid("\xef\xbb\xbf" "test"));
    CHECK(!hj_post_token_valid("bad\r"));
    CHECK(!hj_post_token_valid("bad\n"));
    CHECK(!hj_post_token_valid("bad path"));
    CHECK(!hj_post_token_valid("bad/path"));
    CHECK(!hj_post_token_valid("bad\\path"));
    CHECK(!hj_post_token_valid(".bad"));
    CHECK(hj_post_token_valid("Good:0000-a_bc.xyz"));
    CHECK(hj_post_create(NULL, NULL) == NULL);
    const hj_post_event invalid = event_for(HJ_POST_EXECUTE, workshop, "dispatcher", 0, "boundary");
    RESULT(hj_post_apply(registry, &invalid, &invalid), HJ_POST_INVALID);

    RESULT(apply(registry, HJ_POST_OBSERVE, workshop, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_OBSERVE, other, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_GRANT, workshop, "dispatcher", 0, "initial"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_GRANT, workshop, "extra", 0, "ambiguous"), HJ_POST_CONFLICT);
    RESULT(apply(registry, HJ_POST_GRANT, other, "dispatcher", 0, "duplicate"), HJ_POST_CONFLICT);
    RESULT(apply(registry, HJ_POST_GRANT, other, "extra", 0, "other-role"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_HANDOFF, other, "dispatcher", 1, "occupied"), HJ_POST_CONFLICT);
    hj_post_destroy(registry);
    registry = fresh_registry();
    RESULT(apply(registry, HJ_POST_OBSERVE, workshop, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_OBSERVE, other, "", 0, "host-observation"), HJ_POST_OK);
    RESULT(apply(registry, HJ_POST_GRANT, workshop, "dispatcher", 0, "initial"), HJ_POST_OK);

    uint32_t seed = UINT32_C(2859226165);
    hj_post_address expected_holder = workshop;
    uintmax_t expected_generation = 1;
    size_t handoff_count = 0;
    size_t stale_count = 0;
    size_t current_count = 0;
    size_t wrong_owner_count = 0;
    for (size_t iteration = 0; iteration < 480; iteration++) {
        const hj_post_address candidate = same_address(&expected_holder, &workshop) ? other : workshop;
        switch (next_random(&seed) % UINT32_C(4)) {
        case 0:
            RESULT(apply(registry, HJ_POST_HANDOFF, candidate, "dispatcher", expected_generation, "next"), HJ_POST_OK);
            expected_holder = candidate;
            expected_generation++;
            handoff_count++;
            break;
        case 1:
            RESULT(apply(registry, HJ_POST_EXECUTE, expected_holder, "dispatcher", UINTMAX_MAX, "stale"),
                   HJ_POST_STALE_GENERATION);
            stale_count++;
            break;
        case 2:
            RESULT(apply(registry, HJ_POST_EXECUTE, expected_holder, "dispatcher", expected_generation, "current"),
                   HJ_POST_OK);
            current_count++;
            break;
        default:
            RESULT(apply(registry, HJ_POST_EXECUTE, candidate, "dispatcher", expected_generation, "wrong-owner"),
                   HJ_POST_NOT_OWNER);
            wrong_owner_count++;
            break;
        }
        hj_post_assignment assignment;
        RESULT(hj_post_assignment_for(registry, &expected_holder, &assignment), HJ_POST_OK);
        CHECK(assignment.generation == expected_generation);
        CHECK(same_address(&assignment.holder, &expected_holder));
    }
    CHECK(hj_post_audit_count(registry) == 483);
    hj_post_audit record;
    CHECK(!hj_post_audit_at(registry, 483, &record));
    printf("EDGE_BUCKETS=handoff:%zu,stale:%zu,current:%zu,wrong-owner:%zu\n",
           handoff_count, stale_count, current_count, wrong_owner_count);
    puts("EDGE_CASES=480");
    hj_post_destroy(registry);
}

int main(int argc, char *argv[])
{
    if (argc != 2) {
        return EXIT_FAILURE;
    }
    if (strcmp(argv[1], "route") == 0) {
        routing();
    } else if (strcmp(argv[1], "fork") == 0) {
        fork_behavior();
    } else if (strcmp(argv[1], "manual") == 0) {
        manual_behavior();
    } else if (strcmp(argv[1], "handoff") == 0) {
        handoff_behavior();
    } else if (strcmp(argv[1], "task") == 0) {
        task_behavior();
    } else if (strcmp(argv[1], "edge") == 0) {
        edges();
    } else {
        return EXIT_FAILURE;
    }
    printf("PASS %s\n", argv[1]);
    return EXIT_SUCCESS;
}
