export function repairPending(run) {
  if (run.stage === "input" || !["needs_input", "needs_resolution"].includes(run.status)) return false;
  const info = run.stages[run.stage];
  return Boolean(info?.review && !info.questions?.length &&
    !(info.coordinator_questions?.length ?? (info.review.issues || []).some(i => i.requires_user)) &&
    (run.status === "needs_resolution" || (info.review.issues || []).some(i => i.severity === "blocking")));
}
