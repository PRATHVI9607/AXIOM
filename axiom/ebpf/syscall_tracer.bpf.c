// syscall_tracer.bpf.c — BCC eBPF program that captures security-relevant syscalls.
// Loaded at runtime by axiom/workers/ebpf_worker.py via bcc.BPF(text=...).
// Uses stable syscall tracepoints (arch-independent) and a perf ring buffer.
//
// Scope: the loader defines FILTER_UID (only trace that uid) and/or FILTER_COMMS
// (only trace comms present in the allowed_comms map) via -D flags, so the tracer
// does not observe the whole system unless explicitly asked to.

#include <uapi/linux/ptrace.h>
#include <linux/sched.h>

#define ARG_LEN 128

// Event categories mirrored in RuntimeEvent.event_type on the Python side.
enum evt_type {
    EVT_FILE_OPEN = 1,
    EVT_NET_CONNECT = 2,
    EVT_PROC_EXEC = 3,
    EVT_PRIVILEGE = 4,
};

struct data_t {
    u32 pid;
    u32 tid;
    u32 uid;
    u64 ts_ns;
    u32 etype;
    char comm[TASK_COMM_LEN];
    char arg[ARG_LEN];   // path / target / argv0 depending on etype
};

BPF_PERF_OUTPUT(events);

struct comm_t {
    char comm[TASK_COMM_LEN];
};
BPF_HASH(allowed_comms, struct comm_t, u8, 256);

// Returns 1 when the current task is in scope for tracing.
static __always_inline int in_scope(void) {
#ifdef FILTER_UID
    if ((bpf_get_current_uid_gid() & 0xffffffff) != FILTER_UID)
        return 0;
#endif
#ifdef FILTER_COMMS
    struct comm_t key = {};
    bpf_get_current_comm(&key.comm, sizeof(key.comm));
    if (!allowed_comms.lookup(&key))
        return 0;
#endif
    return 1;
}

static __always_inline void fill_common(struct data_t *d, u32 etype) {
    u64 id = bpf_get_current_pid_tgid();
    d->pid = id >> 32;
    d->tid = (u32)id;
    d->uid = bpf_get_current_uid_gid() & 0xffffffff;
    d->ts_ns = bpf_ktime_get_ns();
    d->etype = etype;
    bpf_get_current_comm(&d->comm, sizeof(d->comm));
}

// File opens — sys_enter_openat carries the pathname pointer.
TRACEPOINT_PROBE(syscalls, sys_enter_openat) {
    if (!in_scope())
        return 0;
    struct data_t data = {};
    fill_common(&data, EVT_FILE_OPEN);
    bpf_probe_read_user_str(&data.arg, sizeof(data.arg), (void *)args->filename);
    events.perf_submit(args, &data, sizeof(data));
    return 0;
}

// Process exec — capture the program path.
TRACEPOINT_PROBE(syscalls, sys_enter_execve) {
    if (!in_scope())
        return 0;
    struct data_t data = {};
    fill_common(&data, EVT_PROC_EXEC);
    bpf_probe_read_user_str(&data.arg, sizeof(data.arg), (void *)args->filename);
    events.perf_submit(args, &data, sizeof(data));
    return 0;
}

// Network connect — records only THAT a connect happened; the destination address
// is not captured (arg is the literal "connect").
TRACEPOINT_PROBE(syscalls, sys_enter_connect) {
    if (!in_scope())
        return 0;
    struct data_t data = {};
    fill_common(&data, EVT_NET_CONNECT);
    __builtin_memcpy(&data.arg, "connect", 8);
    events.perf_submit(args, &data, sizeof(data));
    return 0;
}

// Privilege change — setuid is a strong signal for the GNN's priv_esc feature.
TRACEPOINT_PROBE(syscalls, sys_enter_setuid) {
    if (!in_scope())
        return 0;
    struct data_t data = {};
    fill_common(&data, EVT_PRIVILEGE);
    __builtin_memcpy(&data.arg, "setuid", 7);
    events.perf_submit(args, &data, sizeof(data));
    return 0;
}
