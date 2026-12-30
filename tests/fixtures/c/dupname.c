TRACEPOINT_PROBE(sched, sched_switch)
{
  return h(1);
}
TRACEPOINT_PROBE(sched,
                 sched_switch)
{
  return h(2);
}
