export function hubStatusBody(status) {
  return (status.status_screen_enabled ? status.screen_body : status.body) || "";
}

export function hasBalance(balance) {
  return typeof balance?.balance === "number" && Number.isFinite(balance.balance);
}

export function orderDelegateFocus(container, slots, { isDelegate, status, paymentStatus, hashes }) {
  if (!isDelegate) return;
  const programFirst = status === "approved" && paymentStatus === "paid" && hashes.includes("#/program");
  const order = programFirst ? ["program", "status", "task"] : ["status", "task", "program"];
  for (const key of order) container.append(slots[key]);
}
