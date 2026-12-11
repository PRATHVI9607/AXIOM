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

// Per-process syscall-category histogram, served beside the events so the API can relate
// functions with similar runtime behaviour. Categories: 0 other, 1 file, 2 net, 3 process,
// 4 privilege. Numbers are the x86_64 table; other architectures count everything as 0.
struct hist_key_t {
    char comm[TASK_COMM_LEN];
    u32 cat;
};
BPF_HASH(sys_hist, struct hist_key_t, u64, 4096);

static __always_inline u32 syscall_category(long nr) {
#ifdef __x86_64__
    switch (nr) {
    case 0: case 1: case 2: case 3: case 4: case 5: case 6: case 8: case 17: case 18:
    case 19: case 20: case 21: case 76: case 77: case 78: case 79: case 82: case 83:
    case 84: case 85: case 86: case 87: case 88: case 89: case 90: case 257: case 262:
        return 1;
    case 41: case 42: case 43: case 44: case 45: case 46: case 47: case 48: case 49:
    case 50: case 51: case 52: case 53: case 54: case 55: case 288:
        return 2;
    case 56: case 57: case 58: case 59: case 60: case 61: case 231: case 322:
        return 3;
    case 105: case 106: case 113: case 114: case 117: case 119: case 122: case 123: case 125:
        return 4;
    }
#endif
    return 0;
}

TRACEPOINT_PROBE(raw_syscalls, sys_enter) {
    if (!in_scope())
        return 0;
    struct hist_key_t key = {};
    bpf_get_current_comm(&key.comm, sizeof(key.comm));
    key.cat = syscall_category(args->id);
    sys_hist.increment(key);
    return 0;
}
