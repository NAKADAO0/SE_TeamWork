const device = document.querySelector("#device") as HTMLSelectElement;
const output = document.querySelector("output")!;
const field = document.querySelector("#name") as HTMLInputElement;
async function refresh(selected?: string) {
  const response = await fetch("/devices");
  const names: string[] = await response.json();
  device.replaceChildren(...names.map(name => new Option(name, name)));
  if (selected) device.value = selected;
}
async function post(path: string, body: object) {
  output.textContent = "";
  return fetch(path, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
}
await refresh();
document.querySelectorAll("button").forEach(button => { button.disabled = false; });
document.querySelector("#publish")!.addEventListener("click", async () => {
  const name = field.value.trim();
  if (!name) return;
  const response = await post("/devices", {name});
  if (response.ok) await refresh(name);
  output.textContent = response.ok ? name + "已发布" : "发布失败";
});
document.querySelector("#book")!.addEventListener("click", async () => {
  const name = device.value;
  const slot = (document.querySelector("#slot") as HTMLSelectElement).value;
  const response = await post("/bookings", {name,slot});
  output.textContent = response.status === 201 ? name + "预约成功" :
    response.status === 409 ? "该时段已被预约" : "预约失败";
});
