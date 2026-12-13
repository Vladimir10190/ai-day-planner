const scheduleForm = document.querySelector("#schedule-form");
const scheduleTime = document.querySelector("#schedule-time");
const scheduleSubmit = scheduleForm.querySelector("button");
const scheduleStatus = document.querySelector("#schedule-status");
const scheduleHelp = document.querySelector("#schedule-help");
const scheduleList = document.querySelector("#scheduled-checks");
let scheduleView = 0;
let schedulePoll;
let knownChecks = new Map();

function defaultCheckTime() {
  const formatter = new Intl.DateTimeFormat("en-CA", {
    timeZone: snapshot.timezone, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
  const parts = Object.fromEntries(formatter.formatToParts(new Date(Date.now() + 60_000)).map(part => [part.type, part.value]));
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}:${parts.second}`;
}

function checkTime(instant) {
  return new Intl.DateTimeFormat("ru", {
    timeZone: snapshot.timezone, dateStyle: "short", timeStyle: "medium",
  }).format(new Date(instant));
}

function showChecks(checks) {
  const active = new Set(["waiting", "queued", "running"]);
  const priorChecks = knownChecks;
  knownChecks = new Map(checks.map(check => [check.id, check.status]));
  const started = checks.find(check => check.run_id && priorChecks.has(check.id) && priorChecks.get(check.id) === "waiting");
  if (started) void loadRuns(snapshot.day, started.run_id, true);
  scheduleList.replaceChildren(...checks.map(check => {
    const item = document.createElement("li");
    const status = check.status === "waiting" ? "Ожидает запуска" : runStatuses[check.status];
    item.append(label("strong", `${checkTime(check.starts_at)} · ${status}`));
    if (check.started_at) item.append(label("p", `Фактический старт · ${runTime(check.started_at)}`, "meta"));
    if (check.message) item.append(label("p", check.message, "meta"));
    if (check.run_id) {
      const button = label("button", "Открыть журнал", "secondary");
      button.type = "button";
      button.addEventListener("click", async () => {
        await loadRuns(check.day, check.run_id, check.status === "prepared");
        if (!agentHistory.hidden) agentRuns.focus();
      });
      item.append(button);
    }
    return item;
  }));
  return checks.some(check => active.has(check.status));
}

async function loadChecks(day, view) {
  let needsPolling = false;
  try {
    const result = await fetchAgent(`/api/scheduled-checks?${new URLSearchParams({ day })}`);
    if (view !== scheduleView) return;
    scheduleTime.disabled = !result.can_schedule;
    scheduleSubmit.disabled = scheduleTime.disabled;
    if (!result.can_schedule) setStatus(scheduleStatus, "Сначала сохраните и подтвердите план выбранного дня.");
    needsPolling = showChecks(result.checks);
  } catch {
    if (view !== scheduleView) return;
    setStatus(scheduleStatus, "Не удалось прочитать назначения. Повторяем запрос.", true);
    needsPolling = true;
  }
  if (needsPolling) schedulePoll = setTimeout(() => void loadChecks(day, view), 1500);
}

document.addEventListener("planner-day-loading", () => {
  ++scheduleView;
  clearTimeout(schedulePoll);
  knownChecks = new Map();
  scheduleTime.disabled = scheduleSubmit.disabled = true;
  scheduleList.replaceChildren();
  setStatus(scheduleStatus);
});

document.addEventListener("planner-day", event => {
  scheduleHelp.textContent = `Время запуска указывается в часовом поясе ${snapshot.timezone}. Оставьте сервер включённым.`;
  scheduleTime.value = defaultCheckTime();
  void loadChecks(event.detail, scheduleView);
});

scheduleForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (!snapshot || scheduleSubmit.disabled) return;
  const day = snapshot.day;
  const view = ++scheduleView;
  clearTimeout(schedulePoll);
  scheduleSubmit.disabled = true;
  setStatus(scheduleStatus, "Сохраняем назначение…");
  try {
    const response = await fetch("/api/scheduled-checks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ day, starts_at: scheduleTime.value }),
    });
    const result = await response.json();
    if (view !== scheduleView) return;
    const errors = {
      no_verified_plan: "Сначала сохраните и подтвердите план выбранного дня.",
      past_time: "Выберите будущее время запуска.",
      ambiguous_time: "Это время неоднозначно или пропущено из-за смены часового пояса. Выберите другое.",
    };
    setStatus(scheduleStatus, response.ok ? "Однократная проверка назначена." : errors[result.detail] ?? "Не удалось назначить проверку.", !response.ok);
  } catch {
    if (view === scheduleView) setStatus(scheduleStatus, "Не удалось получить ответ сервера. Проверьте список назначений.", true);
  } finally {
    if (view === scheduleView) await loadChecks(day, view);
  }
});
