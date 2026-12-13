const agentForm = document.querySelector("#agent-form");
const agentGoal = document.querySelector("#agent-goal");
const startAgent = agentForm.querySelector("button");
const agentConfig = document.querySelector("#agent-config");
const agentHistory = document.querySelector("#agent-history");
const agentRuns = document.querySelector("#agent-runs");
const agentState = document.querySelector("#agent-state");
const agentLog = document.querySelector("#agent-log");
const runStatuses = {
  queued: "В очереди", running: "Выполняется", prepared: "Предложение готово",
  configuration_required: "Требуется настройка", failed: "Ошибка", limit: "Лимит запросов",
  incomplete: "Без предложения", interrupted: "Прервано",
  current: "План актуален",
};
const logKinds = {
  model_call: "Обращение к модели", model_error: "Ошибка модели", model_note: "Ответ модели",
  tool_call: "Вызов", tool_result: "Результат",
  scheduled_start: "Запуск по расписанию",
};

let agentDay = null;
let agentReady = false;
let runView = 0;
let pollTimer;
let logSignature = "";

function runTime(utc) {
  const time = new Date(utc.replace(" ", "T") + "Z");
  return new Intl.DateTimeFormat("ru", { hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: snapshot?.timezone }).format(time);
}

async function fetchAgent(url, options) {
  const response = await fetch(url, { cache: "no-store", ...options });
  if (!response.ok) throw new Error("agent request failed");
  return response.json();
}

function renderRun(run) {
  const title = `${runStatuses[run.status]} · обращений к модели: ${run.steps}`;
  setStatus(agentState, [title, run.message].filter(Boolean).join(". "), ["failed", "limit", "configuration_required"].includes(run.status));
  const signature = `${run.id}/${run.log.at(-1)?.id ?? 0}`;
  if (logSignature === signature) return;
  logSignature = signature;
  agentLog.replaceChildren(...run.log.map(entry => {
    const item = document.createElement("li");
    const time = runTime(entry.created_at);
    const action = `${time} · ${logKinds[entry.kind]}${entry.payload.name ? ` · ${entry.payload.name}` : ""}`;
    if (entry.kind === "model_call") {
      item.append(label("span", `${action} №${entry.step}`));
      return item;
    }
    const details = document.createElement("details");
    details.append(label("summary", action), label("pre", JSON.stringify(entry.payload, null, 2)));
    item.append(details);
    return item;
  }));
}

function runOption(run) {
  const source = run.scheduled_check_id ? "По расписанию" : "Вручную";
  return `${runTime(run.created_at)} · ${source} · ${runStatuses[run.status]} · №${run.id}`;
}

async function viewRun(id, view, wasActive = false) {
  try {
    const run = await fetchAgent(`/api/agent/runs/${id}`);
    if (view !== runView) return;
    renderRun(run);
    const choice = agentRuns.selectedOptions[0];
    if (choice) choice.textContent = runOption(run);
    if (["queued", "running"].includes(run.status)) {
      pollTimer = setTimeout(() => void viewRun(id, view, true), 700);
    } else if (wasActive && run.status === "prepared" && run.proposal && snapshot?.day === run.day) {
      renderProposal(run.proposal);
    }
  } catch {
    if (view !== runView) return;
    setStatus(agentState, "Не удалось загрузить ход выполнения. Повторяем чтение журнала.", true);
    pollTimer = setTimeout(() => void viewRun(id, view, wasActive), 2500);
  }
}

async function loadRuns(day, preferredId, newRun = false) {
  const view = ++runView;
  clearTimeout(pollTimer);
  agentDay = day;
  startAgent.disabled = true;
  try {
    const data = await fetchAgent(`/api/agent/runs?${new URLSearchParams({ day })}`);
    if (view !== runView) return;
    agentReady = data.ready;
    startAgent.disabled = !agentReady;
    if (data.demo) {
      setStatus(agentConfig, "Учебная демонстрация · тестовый клиент без внешнего API");
    } else {
      setStatus(agentConfig, agentReady ? "" : "Для запуска укажите LLM_API_KEY в .env и перезапустите сервер.");
    }
    agentHistory.hidden = !data.runs.length;
    agentRuns.replaceChildren(...data.runs.map(run => {
      const option = label("option", runOption(run));
      option.value = run.id;
      return option;
    }));
    if (data.runs.some(run => run.id === preferredId)) agentRuns.value = preferredId;
    if (agentRuns.value) void viewRun(agentRuns.value, view, newRun);
  } catch {
    if (view === runView) setStatus(agentConfig, "Не удалось загрузить историю агента.", true);
  }
}

document.addEventListener("planner-day-loading", () => {
  ++runView;
  clearTimeout(pollTimer);
  startAgent.disabled = true;
  agentHistory.hidden = true;
});

document.addEventListener("planner-day", event => {
  const previous = agentDay === event.detail ? Number(agentRuns.value) : null;
  void loadRuns(event.detail, previous);
});

agentRuns.addEventListener("change", () => {
  clearTimeout(pollTimer);
  agentLog.replaceChildren();
  logSignature = "";
  void viewRun(agentRuns.value, ++runView);
});

agentForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (!agentReady || startAgent.disabled || !snapshot) return;
  const goal = agentGoal.value.trim();
  if (!goal) {
    setStatus(agentConfig, "Введите поручение.", true);
    return;
  }
  const day = snapshot.day;
  startAgent.disabled = true;
  setStatus(agentConfig, "Запускаем агента…");
  try {
    const run = await fetchAgent("/api/agent/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ day, goal }),
    });
    if (snapshot?.day === day) await loadRuns(day, run.id, true);
  } catch {
    if (snapshot?.day === day) {
      setStatus(agentConfig, "Не удалось запустить агента.", true);
      startAgent.disabled = false;
    }
  }
});
