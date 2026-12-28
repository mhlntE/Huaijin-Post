#include "huaijin_post.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

enum { LAB_THREADS = 10 };

typedef enum { LINE_OK, LINE_END, LINE_INVALID, LINE_IO } line_status;
typedef struct {
    const void *issuer;
    hj_post_event approved;
    const hj_post_address *confirmed_by;
} lab_evidence;

typedef struct {
    hj_post_address destination;
    hj_post_assignment before;
    hj_post_assignment after;
    size_t matches;
    size_t audit_count;
    hj_post_result old_operation;
    hj_post_result new_operation;
    bool old_execution_retained;
    bool old_rejection_recorded;
} lab_report;

static const hj_post_scope lab_scope = {"lab", "example-account", "stdin"};
static const char lab_role[] = "dispatch-desk";

static int report_error(const char *error, size_t row, int exit_status)
{
    if (row == 0) {
        fprintf(stderr, "{\"error\":\"%s\"}\n", error);
    } else {
        fprintf(stderr, "{\"error\":\"%s\",\"row\":%zu}\n", error, row);
    }
    return exit_status;
}

static line_status read_thread_id(char output[HJ_POST_TOKEN_CAP], bool first_line)
{
    size_t length = 0;
    int byte = fgetc(stdin);
    if (first_line && byte == 0xef) {
        if (fgetc(stdin) != 0xbb || fgetc(stdin) != 0xbf) {
            return ferror(stdin) ? LINE_IO : LINE_INVALID;
        }
        byte = fgetc(stdin);
    }
    for (; byte != EOF && byte != '\n'; byte = fgetc(stdin)) {
        if (byte == '\r') {
            if (fgetc(stdin) != '\n') {
                return ferror(stdin) ? LINE_IO : LINE_INVALID;
            }
            break;
        }
        if (byte == 0 || length == HJ_POST_TOKEN_CAP - 1) {
            return LINE_INVALID;
        }
        output[length++] = (char)byte;
    }
    if (ferror(stdin)) {
        return LINE_IO;
    }
    if (byte == EOF && length == 0) {
        return LINE_END;
    }
    output[length] = '\0';
    return hj_post_token_valid(output) ? LINE_OK : LINE_INVALID;
}

static int read_addresses(hj_post_address addresses[LAB_THREADS])
{
#ifdef _WIN32
    /* Avoid Ctrl-Z EOF and newline translation when validating the byte stream. */
    if (_setmode(_fileno(stdin), _O_BINARY) == -1) {
        return report_error("input_io", 0, EXIT_FAILURE);
    }
#endif
    for (size_t index = 0; index < LAB_THREADS; index++) {
        addresses[index].scope = lab_scope;
        switch (read_thread_id(addresses[index].thread_id, index == 0)) {
        case LINE_END: return report_error("thread_count", index + 1, 2);
        case LINE_INVALID: return report_error("invalid_thread_id", index + 1, 2);
        case LINE_IO: return report_error("input_io", index + 1, EXIT_FAILURE);
        case LINE_OK: break;
        }
        for (size_t candidate = 0; candidate < index; candidate++) {
            if (strcmp(addresses[candidate].thread_id, addresses[index].thread_id) == 0) {
                return report_error("duplicate_thread_id", index + 1, 2);
            }
        }
    }
    if (fgetc(stdin) != EOF) {
        return report_error("thread_count", LAB_THREADS + 1, 2);
    }
    return ferror(stdin) ? report_error("input_io", 0, EXIT_FAILURE) : 0;
}

static bool same_lab_address(const hj_post_address *first, const hj_post_address *second)
{
    return strcmp(first->scope.platform, second->scope.platform) == 0 &&
           strcmp(first->scope.account, second->scope.account) == 0 &&
           strcmp(first->scope.host, second->scope.host) == 0 &&
           strcmp(first->thread_id, second->thread_id) == 0;
}

static bool verify_lab_event(const hj_post_event *event, const void *evidence, void *context)
{
    /* The lab is the synthetic issuer. Input lines supply addresses only. */
    const lab_evidence *receipt = evidence;
    if (receipt == NULL || receipt->issuer != context ||
        receipt->approved.kind != event->kind || receipt->approved.generation != event->generation ||
        !same_lab_address(&receipt->approved.thread, &event->thread) ||
        strcmp(receipt->approved.role, event->role) != 0 || strcmp(receipt->approved.task, event->task) != 0 ||
        strcmp(receipt->approved.source, event->source) != 0) {
        return false;
    }
    return event->kind != HJ_POST_HANDOFF ||
           (receipt->confirmed_by != NULL && same_lab_address(receipt->confirmed_by, &event->thread));
}

static hj_post_event make_lab_event(hj_post_event_kind kind, const hj_post_address *address,
                                   const char *role, const char *task, uintmax_t generation, const char *source)
{
    hj_post_event event = {.kind = kind, .thread = *address, .generation = generation};
    snprintf(event.role, sizeof(event.role), "%s", role);
    snprintf(event.task, sizeof(event.task), "%s", task);
    snprintf(event.source, sizeof(event.source), "%s", source);
    return event;
}

static hj_post_result submit_lab_event(hj_post_registry *registry, const void *permit, const hj_post_event *event,
                                       const hj_post_address *confirmed_by)
{
    const lab_evidence evidence = {.issuer = permit, .approved = *event, .confirmed_by = confirmed_by};
    return hj_post_apply(registry, event, &evidence);
}

static hj_post_result lab_event(hj_post_registry *registry, const void *permit, hj_post_event_kind kind,
                                const hj_post_address *address, uintmax_t generation, const char *source)
{
    const char *role = kind == HJ_POST_OBSERVE ? "" : lab_role;
    const hj_post_event event = make_lab_event(kind, address, role, "", generation, source);
    return submit_lab_event(registry, permit, &event, kind == HJ_POST_HANDOFF ? address : NULL);
}

static void inspect_history(const hj_post_registry *registry, lab_report *report)
{
    report->audit_count = hj_post_audit_count(registry);
    for (size_t index = 0; index < report->audit_count; index++) {
        hj_post_audit record;
        if (!hj_post_audit_at(registry, index, &record) || record.event.kind != HJ_POST_EXECUTE ||
            strcmp(record.event.thread.thread_id, report->before.holder.thread_id) != 0) {
            continue;
        }
        if (record.result == HJ_POST_OK && record.applied_generation == report->before.generation) {
            report->old_execution_retained = true;
        }
        if (record.result == HJ_POST_STALE_GENERATION && record.event.generation == report->before.generation &&
            record.applied_generation == report->after.generation) {
            report->old_rejection_recorded = true;
        }
    }
}

static bool run_experiment(hj_post_registry *registry, const void *permit,
                           const hj_post_address addresses[LAB_THREADS], size_t target_index, lab_report *report)
{
    for (size_t index = 0; index < LAB_THREADS; index++) {
        if (lab_event(registry, permit, HJ_POST_OBSERVE, &addresses[index], 0, "lab-observation") != HJ_POST_OK) {
            return false;
        }
    }
    const hj_post_address *target = &addresses[target_index];
    const hj_post_address *next = &addresses[(target_index + 1) % LAB_THREADS];
    if (hj_post_route(registry, target, &report->destination) != HJ_POST_OK) {
        return false;
    }
    for (size_t index = 0; index < LAB_THREADS; index++) {
        if (strcmp(addresses[index].thread_id, report->destination.thread_id) == 0) {
            report->matches++;
        }
    }
    if (report->matches != 1 ||
        lab_event(registry, permit, HJ_POST_GRANT, &report->destination, 0, "engineering-dispatch") != HJ_POST_OK ||
        hj_post_assignment_for(registry, target, &report->before) != HJ_POST_OK ||
        lab_event(registry, permit, HJ_POST_EXECUTE, target, report->before.generation, "lab-before-handoff") != HJ_POST_OK ||
        lab_event(registry, permit, HJ_POST_HANDOFF, next, report->before.generation, "lab-handoff") != HJ_POST_OK ||
        hj_post_assignment_for(registry, next, &report->after) != HJ_POST_OK) {
        return false;
    }
    report->old_operation =
        lab_event(registry, permit, HJ_POST_EXECUTE, target, report->before.generation, "lab-old-execution");
    report->new_operation =
        lab_event(registry, permit, HJ_POST_EXECUTE, next, report->after.generation, "lab-new-execution");
    inspect_history(registry, report);
    return report->old_operation == HJ_POST_STALE_GENERATION && report->new_operation == HJ_POST_OK &&
           report->old_execution_retained && report->old_rejection_recorded;
}

static int write_report(const lab_report *report, size_t target)
{
    /* Every interpolated string is a validated ASCII token or a fixed label. */
    const int written = printf(
        "{\"schema\":\"huaijin-post/thread-lab/1\",\"mode\":\"synthetic_authorization\","
        "\"provenance\":\"engineering_dispatch\",\"host_native_subagent\":false,\"host_delivery\":\"not_attempted\","
        "\"scope\":{\"platform\":\"%s\",\"account\":\"%s\",\"host\":\"%s\"},\"input_threads\":%d,"
        "\"route\":{\"target_index\":%zu,\"target_thread_id\":\"%s\",\"matches\":%zu,\"non_targets\":%zu},"
        "\"handoff\":{\"role\":\"%s\",\"from_thread_id\":\"%s\",\"to_thread_id\":\"%s\","
        "\"before_generation\":%" PRIuMAX ",\"after_generation\":%" PRIuMAX ","
        "\"old_operation\":\"%s\",\"new_operation\":\"%s\",\"old_execution_retained\":%s,"
        "\"old_rejection_recorded\":%s,\"audit_records\":%zu}}\n",
        lab_scope.platform, lab_scope.account, lab_scope.host, LAB_THREADS,
        target + 1, report->destination.thread_id, report->matches, LAB_THREADS - report->matches,
        report->after.role, report->before.holder.thread_id, report->after.holder.thread_id,
        report->before.generation, report->after.generation,
        hj_post_result_name(report->old_operation), hj_post_result_name(report->new_operation),
        report->old_execution_retained ? "true" : "false", report->old_rejection_recorded ? "true" : "false",
        report->audit_count);
    if (written < 0 || fflush(stdout) == EOF) {
        return report_error("output_io", 0, EXIT_FAILURE);
    }
    return EXIT_SUCCESS;
}

typedef struct {
    const char *role;
    const char *task;
} work_order;

static const work_order duty_orders[] = {
    {"commander", "coordinate"},
    {"engineering-command", "direct-engineering"},
    {"identity", "verify-identity"},
    {"delivery", "check-delivery"},
    {"release", "prepare-release"},
    {"contract", "check-contract"},
    {"archive", "record-evidence"},
    {"audit", "review"},
};

typedef struct {
    hj_post_result status;
    hj_post_assignment assignment;
} duty_state;

typedef struct {
    duty_state before[LAB_THREADS];
    duty_state after[LAB_THREADS];
    lab_report transition;
    hj_post_result engineering_over_role;
    hj_post_result worker_over_task;
    hj_post_result worker_own_task;
    hj_post_result seat_09_execution;
    hj_post_result seat_10_execution_before;
    hj_post_result handoff_without_confirmation;
    hj_post_result replayed_order;
} duty_report;

static hj_post_result duty_event(hj_post_registry *registry, const void *permit, hj_post_event_kind kind,
                                 const hj_post_address *address, work_order order, uintmax_t generation)
{
    const char *source = kind == HJ_POST_GRANT ? "engineering-work-order" : "lab-duty-operation";
    const hj_post_event event = make_lab_event(kind, address, order.role, order.task, generation, source);
    return submit_lab_event(registry, permit, &event, NULL);
}

static bool record_duty_state(const hj_post_registry *registry, const hj_post_address addresses[LAB_THREADS],
                              duty_state state[LAB_THREADS])
{
    for (size_t index = 0; index < LAB_THREADS; index++) {
        state[index].status = hj_post_assignment_for(registry, &addresses[index], &state[index].assignment);
        if (state[index].status != HJ_POST_OK && state[index].status != HJ_POST_PENDING) {
            return false;
        }
    }
    return true;
}

static bool prepare_duty_lab(hj_post_registry *registry, const void *permit,
                             const hj_post_address addresses[LAB_THREADS], duty_report *report)
{
    for (size_t index = 0; index < LAB_THREADS; index++) {
        if (lab_event(registry, permit, HJ_POST_OBSERVE, &addresses[index], 0, "lab-observation") != HJ_POST_OK) {
            return false;
        }
    }
    const size_t duty_count = sizeof(duty_orders) / sizeof(duty_orders[0]);
    for (size_t index = 0; index < duty_count; index++) {
        if (duty_event(registry, permit, HJ_POST_GRANT, &addresses[index], duty_orders[index], 0) != HJ_POST_OK) {
            return false;
        }
    }
    return record_duty_state(registry, addresses, report->before) &&
           report->before[8].status == HJ_POST_PENDING && report->before[9].status == HJ_POST_PENDING;
}

static bool verify_duty_bounds(hj_post_registry *registry, const void *permit,
                               const hj_post_address addresses[LAB_THREADS], duty_report *report)
{
    const work_order commander = duty_orders[0];
    const hj_post_assignment *current = &report->transition.before;
    report->engineering_over_role =
        duty_event(registry, permit, HJ_POST_EXECUTE, &addresses[1], commander, current->generation);
    report->seat_09_execution =
        duty_event(registry, permit, HJ_POST_EXECUTE, &addresses[8], commander, current->generation);
    report->seat_10_execution_before =
        duty_event(registry, permit, HJ_POST_EXECUTE, &addresses[9], commander, current->generation);

    const work_order wrong_task = {.role = duty_orders[2].role, .task = duty_orders[3].task};
    const hj_post_assignment *worker = &report->before[2].assignment;
    report->worker_over_task =
        duty_event(registry, permit, HJ_POST_EXECUTE, &worker->holder, wrong_task, worker->generation);
    report->worker_own_task =
        duty_event(registry, permit, HJ_POST_EXECUTE, &worker->holder, duty_orders[2], worker->generation);

    return report->engineering_over_role == HJ_POST_NOT_OWNER &&
           report->seat_09_execution == HJ_POST_NOT_OWNER && report->seat_10_execution_before == HJ_POST_NOT_OWNER &&
           report->worker_over_task == HJ_POST_TASK_DENIED && report->worker_own_task == HJ_POST_OK;
}

static bool run_duty_experiment(hj_post_registry *registry, const void *permit,
                                const hj_post_address addresses[LAB_THREADS], duty_report *report)
{
    const work_order commander = duty_orders[0];
    lab_report *transition = &report->transition;
    if (!prepare_duty_lab(registry, permit, addresses, report) ||
        hj_post_role_assignment(registry, commander.role, &transition->before) != HJ_POST_OK ||
        !verify_duty_bounds(registry, permit, addresses, report)) {
        return false;
    }
    const hj_post_event original_order =
        make_lab_event(HJ_POST_EXECUTE, &transition->before.holder, transition->before.role, transition->before.task,
                       transition->before.generation, "lab-original-order");
    if (submit_lab_event(registry, permit, &original_order, NULL) != HJ_POST_OK) {
        return false;
    }

    const hj_post_event handoff =
        make_lab_event(HJ_POST_HANDOFF, &addresses[9], commander.role, "", transition->before.generation, "lab-handoff");
    report->handoff_without_confirmation = submit_lab_event(registry, permit, &handoff, NULL);
    if (report->handoff_without_confirmation != HJ_POST_UNTRUSTED ||
        submit_lab_event(registry, permit, &handoff, &addresses[9]) != HJ_POST_OK ||
        hj_post_role_assignment(registry, commander.role, &transition->after) != HJ_POST_OK ||
        hj_post_route(registry, &transition->after.holder, &transition->destination) != HJ_POST_OK ||
        !record_duty_state(registry, addresses, report->after)) {
        return false;
    }

    transition->old_operation = duty_event(registry, permit, HJ_POST_EXECUTE, &transition->before.holder,
                                           commander, transition->before.generation);
    report->replayed_order = submit_lab_event(registry, permit, &original_order, NULL);
    transition->new_operation = duty_event(registry, permit, HJ_POST_EXECUTE, &transition->destination,
                                           commander, transition->after.generation);
    inspect_history(registry, transition);
    return transition->old_operation == HJ_POST_STALE_GENERATION &&
           report->replayed_order == HJ_POST_STALE_GENERATION && transition->new_operation == HJ_POST_OK &&
           transition->old_execution_retained && transition->old_rejection_recorded;
}

static void print_address(const hj_post_address *address)
{
    printf("{\"platform\":\"%s\",\"account\":\"%s\",\"host\":\"%s\",\"thread_id\":\"%s\"}",
           address->scope.platform, address->scope.account, address->scope.host, address->thread_id);
}

static void print_duty_state(const duty_state *state)
{
    if (state->status == HJ_POST_PENDING) {
        printf("{\"status\":\"%s\",\"role\":null,\"task\":null,\"generation\":null,\"source\":null}",
               hj_post_result_name(state->status));
        return;
    }
    printf("{\"status\":\"%s\",\"role\":\"%s\",\"task\":\"%s\",\"generation\":%" PRIuMAX ",\"source\":\"%s\"}",
           hj_post_result_name(state->status), state->assignment.role, state->assignment.task,
           state->assignment.generation, state->assignment.source);
}

static int write_duty_report(const hj_post_address addresses[LAB_THREADS], const duty_report *report)
{
    printf("{\"schema\":\"huaijin-post/duty-lab/1\",\"mode\":\"synthetic_authorization\","
           "\"provenance\":\"engineering_dispatch\",\"host_native_subagent\":false,\"host_delivery\":\"not_attempted\","
           "\"input_threads\":%d,\"seats\":[", LAB_THREADS);
    for (size_t index = 0; index < LAB_THREADS; index++) {
        printf("%s{\"seat\":%zu,\"thread_id\":\"%s\",\"before\":", index == 0 ? "" : ",", index + 1,
               addresses[index].thread_id);
        print_duty_state(&report->before[index]);
        printf(",\"after\":");
        print_duty_state(&report->after[index]);
        putchar('}');
    }
    const lab_report *transition = &report->transition;
    printf("],\"checks\":{\"engineering_over_role\":\"%s\",\"worker_over_task\":\"%s\",\"worker_own_task\":\"%s\","
           "\"seat_09_execution\":\"%s\",\"seat_10_execution_before\":\"%s\",\"handoff_without_confirmation\":\"%s\","
           "\"old_execution\":\"%s\",\"replayed_order\":\"%s\",\"new_execution\":\"%s\","
           "\"old_execution_retained\":%s,\"old_rejection_recorded\":%s},\"handoff\":{\"from\":",
           hj_post_result_name(report->engineering_over_role), hj_post_result_name(report->worker_over_task),
           hj_post_result_name(report->worker_own_task), hj_post_result_name(report->seat_09_execution),
           hj_post_result_name(report->seat_10_execution_before), hj_post_result_name(report->handoff_without_confirmation),
           hj_post_result_name(transition->old_operation), hj_post_result_name(report->replayed_order),
           hj_post_result_name(transition->new_operation), transition->old_execution_retained ? "true" : "false",
           transition->old_rejection_recorded ? "true" : "false");
    print_address(&transition->before.holder);
    printf(",\"to\":");
    print_address(&transition->destination);
    printf(",\"before_generation\":%" PRIuMAX ",\"after_generation\":%" PRIuMAX
           ",\"recipient_confirmed\":true,\"audit_records\":%zu}}\n",
           transition->before.generation, transition->after.generation, transition->audit_count);
    if (fflush(stdout) == EOF || ferror(stdout)) {
        return report_error("output_io", 0, EXIT_FAILURE);
    }
    return EXIT_SUCCESS;
}

static size_t parse_target(const char *argument)
{
    if (strcmp(argument, "10") == 0) {
        return 10;
    }
    if (argument[0] >= '1' && argument[0] <= '9' && argument[1] == '\0') {
        return (size_t)(argument[0] - '0');
    }
    return 0;
}

int main(int argc, char *argv[])
{
    if (argc == 2 && strcmp(argv[1], "--help") == 0) {
        puts("Usage: huaijin-post thread-lab [target-index]");
        puts("       huaijin-post duty-lab");
        puts("Read exactly ten distinct thread IDs from stdin, one per line. Target index: 1-10 (default: 1).");
        puts("Report local synthetic authorization and handoff as JSON.");
        return EXIT_SUCCESS;
    }
    const bool duty_mode = argc == 2 && strcmp(argv[1], "duty-lab") == 0;
    const bool thread_mode = (argc == 2 || argc == 3) && strcmp(argv[1], "thread-lab") == 0;
    if (!duty_mode && !thread_mode) {
        return report_error("usage", 0, 2);
    }
    const size_t target = argc == 3 ? parse_target(argv[2]) : 1;
    if (target == 0) {
        return report_error("invalid_target_index", 0, 2);
    }
    hj_post_address addresses[LAB_THREADS] = {0};
    const int input_result = read_addresses(addresses);
    if (input_result != 0) {
        return input_result;
    }
    char lab_permit = 0;
    hj_post_registry *registry = hj_post_create(verify_lab_event, &lab_permit);
    if (registry == NULL) {
        return report_error("no_memory", 0, EXIT_FAILURE);
    }
    if (duty_mode) {
        duty_report report = {0};
        const bool completed = run_duty_experiment(registry, &lab_permit, addresses, &report);
        hj_post_destroy(registry);
        return completed ? write_duty_report(addresses, &report) : report_error("experiment_failed", 0, EXIT_FAILURE);
    }
    lab_report report = {0};
    const bool completed = run_experiment(registry, &lab_permit, addresses, target - 1, &report);
    hj_post_destroy(registry);
    return completed ? write_report(&report, target - 1) : report_error("experiment_failed", 0, EXIT_FAILURE);
}
