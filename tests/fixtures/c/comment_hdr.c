int x;
TRACEPOINT_PROBE(sched, sched_switch)
/* probe body */
{ return helper(); }
