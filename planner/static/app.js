const dayInput = document.querySelector("#day");
const taskList = document.querySelector("#tasks");
const eventList = document.querySelector("#events");
const form = document.querySelector("#task-form");
const fields = document.querySelector("#task-fields");
const formStatus = document.querySelector("#form-status");
const pageStatus = document.querySelector("#page-status");
const planForm = document.querySelector("#plan-form");
const planFields = document.querySelector("#plan-fields");
const planStatus = document.querySelector("#plan-status");
const draftRows = document.querySelector("#draft-rows");
const proposalPanel = document.querySelector("#proposal");
const changesList = document.querySelector("#changes");
const decisionStatus = document.querySelector("#decision-status");
const confirmButton = document.querySelector("#confirm-plan");
const rejectButton = document.querySelector("#reject-plan");
const priorityNames = { urgent: "срочный", high: "высокий", normal: "обычный", low: "низкий" };
let snapshot = null;
let proposal = null;
let busy = false;

function setStatus(element, message = "", error = false) {
  element.textContent = message;
  element.classList.toggle("error", error);
}

function label(tag, text, className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}

function setBusy(value) {
  busy = value;
  dayInput.disabled = busy;
  fields.disabled = busy || !snapshot;
  planFields.disabled = busy || !snapshot?.tasks.length;
  const status = proposal?.status;
  confirmButton.hidden = !["pending", "applied", "mismatch"].includes(status);
  confirmButton.disabled = busy || !snapshot;
  rejectButton.hidden = status !== "pending";
  rejectButton.disabled = busy || !snapshot;
}

function draftField(text, name, type, value, title) {
  const field = label("label", text, name === "reason" ? "draft-reason" : "");
  const input = document.createElement("input");
  input.type = type;
  input.name = name;
  input.value = value ?? "";
  input.setAttribute("aria-label", `${text} — ${title}`);
  if (name === "reason") input.maxLength = 1000;
  field.append(input);
  return field;
}

function intervalText(slot) {
  return slot ? `${slot.start_time}–${slot.end_time}` : "без интервала";
}

function renderProposal(plan) {
  proposal = plan;
  proposalPanel.hidden = !plan;
  if (!plan) return;
  changesList.replaceChildren(...plan.changes.map(change => {
    const row = document.createElement("li");
    const timing = `${intervalText(change.before)} → ${intervalText(change.after)}`;
    const sameSlot = change.before && intervalText(change.before) === intervalText(change.after);
    row.append(label("strong", change.title), label("span", sameSlot ? `${timing} · время сохраняется` : timing));
    if (change.reason) row.append(label("p", change.reason, "meta"));
    return row;
  }));
  const messages = {
    pending: "Предложение прошло проверку и ждёт подтверждения.",
    stale: plan.replan_run_id
      ? "Данные изменились. Агент готовит новое предложение по актуальным задачам."
      : "Данные изменились. Проверьте актуальные задачи и подготовьте новое предложение.",
    rejected: "Предложение отклонено.",
    applied: "Записано, сверка не завершена. Повторите сверку.",
    verified: "План сохранён. Повторное чтение SQLite подтвердило интервалы задач и фиксированные события.",
    mismatch: "План записан, при сверке найдено расхождение.",
  };
  const details = [];
  if (plan.status === "mismatch") {
    if (!plan.verification.fixed_events_match) details.push("Изменились фиксированные события.");
    for (const difference of plan.verification.differences) {
      const title = plan.changes.find(item => item.task_id === difference.task_id)?.title ?? `Задача ${difference.task_id}`;
      details.push(`${title} — ожидалось ${intervalText(difference.expected)}, прочитано ${intervalText(difference.actual)}.`);
    }
  }
  setStatus(decisionStatus, [messages[plan.status], ...details].join(" "), ["stale", "mismatch", "applied"].includes(plan.status));
  confirmButton.textContent = plan.status === "pending" ? "Подтвердить" : "Повторить сверку";
  setBusy(busy);
}

function renderDay(data) {
  snapshot = data;
  dayInput.value = data.day;
  const zone = data.timezone === "Europe/Moscow" ? "московское время" : data.timezone;
  document.querySelector("#work-hours").textContent = `09:00–18:00 · ${zone}`;
  const slots = new Map(data.placements.map(slot => [slot.task_id, slot]));
  const titles = new Map(data.tasks.map(task => [task.id, task.title]));
  taskList.replaceChildren(...data.tasks.map(task => {
    const item = document.createElement("li");
    const details = `${task.duration_minutes} мин · ${priorityNames[task.priority]} · до ${task.due_time} · ${intervalText(slots.get(task.id))}`;
    item.append(label("strong", task.title), label("span", details, "meta"));
    return item;
  }));
  const calendar = [
    ...data.events.map(event => ({ ...event, type: "Фиксированное событие" })),
    ...data.placements.map(slot => ({ ...slot, title: titles.get(slot.task_id), type: "Размещённая задача" })),
  ].sort((a, b) => a.start_time.localeCompare(b.start_time));
  eventList.replaceChildren(...calendar.map(event => {
    const item = document.createElement("li");
    const time = label("span", `${event.start_time}–${event.end_time}`, "event-time");
    const details = document.createElement("div");
    details.append(label("strong", event.title), label("span", event.type, "meta"));
    item.append(time, details);
    return item;
  }));

  if (!data.tasks.length) taskList.append(label("li", "На этот день задач пока нет.", "empty"));
  if (!calendar.length) eventList.append(label("li", "На этот день нет занятых интервалов.", "empty"));

  draftRows.replaceChildren(...data.tasks.map(task => {
    const row = document.createElement("div");
    row.className = "draft-row";
    row.dataset.taskId = task.id;
    const slot = slots.get(task.id);
    row.append(
      label("strong", task.title),
      draftField("Начало", "start_time", "time", slot?.start_time, task.title),
      draftField("Окончание", "end_time", "time", slot?.end_time, task.title),
      draftField("Причина", "reason", "text", "", task.title),
    );
    return row;
  }));
  if (!data.tasks.length) draftRows.append(label("p", "Добавьте задачу, чтобы подготовить план.", "meta"));
  renderProposal(data.proposal);
  document.dispatchEvent(new CustomEvent("planner-day", { detail: data.day }));
}

async function loadDay(day = "") {
  snapshot = null;
  document.dispatchEvent(new CustomEvent("planner-day-loading"));
  renderProposal(null);
  draftRows.replaceChildren();
  setBusy(true);
  setStatus(planStatus);
  setStatus(pageStatus, "Загружаем день…");
  taskList.replaceChildren();
  eventList.replaceChildren();
  try {
    const query = day ? `?${new URLSearchParams({ day })}` : "";
    const response = await fetch(`/api/day${query}`, { cache: "no-store" });
    if (!response.ok) throw new Error("day request failed");
    renderDay(await response.json());
    setStatus(pageStatus);
  } catch {
    setStatus(pageStatus, "Не удалось загрузить день. Выберите дату снова или обновите страницу.", true);
  } finally {
    setBusy(false);
  }
}

dayInput.addEventListener("change", () => {
  setStatus(formStatus);
  void loadDay(dayInput.value);
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (fields.disabled) return;
  const values = new FormData(form);
  const task = {
    day: dayInput.value,
    title: values.get("title").trim(),
    duration_minutes: Number(values.get("duration_minutes")),
    priority: values.get("priority"),
    due_time: values.get("due_time"),
  };
  if (!task.title) {
    setStatus(formStatus, "Введите название задачи.", true);
    form.elements.title.focus();
    return;
  }

  setBusy(true);
  setStatus(formStatus, "Сохраняем задачу…");
  try {
    const response = await fetch("/api/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(task),
    });
    if (!response.ok) {
      const message = response.status === 422 ? "Проверьте значения в форме." : "Не удалось сохранить задачу.";
      setStatus(formStatus, message, true);
      return;
    }
    form.reset();
    setStatus(formStatus, "Задача сохранена.");
    await loadDay(task.day);
    if (!fields.disabled) form.elements.title.focus();
  } catch {
    setStatus(formStatus, "Не удалось получить ответ сервера. Обновите список перед повторной отправкой.", true);
  } finally {
    setBusy(false);
  }
});

function planErrorMessage(error) {
  const taskName = id => snapshot.tasks.find(task => task.id === id)?.title ?? `Задача ${id}`;
  const fixedEvent = snapshot.events.find(event => event.id === error.event_id);
  const errors = {
    duplicate_task: "задача указана дважды",
    unknown_task: "задача не найдена на выбранный день",
    incomplete_interval: "задайте и начало, и окончание",
    missing_reason: "укажите причину отсутствия интервала",
    invalid_interval: "окончание должно быть позже начала",
    outside_working_hours: "интервал выходит за рабочие часы 09:00–18:00",
    incorrect_duration: "интервал отличается от длительности задачи",
    deadline_exceeded: "окончание позже срока задачи",
    missing_move_reason: "укажите причину переноса",
    event_overlap: `пересечение с событием «${fixedEvent?.title ?? error.event_id}»`,
    task_overlap: `пересечение с задачей «${taskName(error.other_task_id)}»`,
    missing_task: "задача пропущена",
  };
  return `${taskName(error.task_id)} — ${errors[error.code] ?? error.code}.`;
}

planForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (busy || !snapshot?.tasks.length) return;
  const items = Array.from(draftRows.children, row => ({
    task_id: Number(row.dataset.taskId),
    start_time: row.querySelector('[name="start_time"]').value || null,
    end_time: row.querySelector('[name="end_time"]').value || null,
    reason: row.querySelector('[name="reason"]').value,
  }));
  setBusy(true);
  setStatus(planStatus, "Проверяем интервалы…");
  try {
    const response = await fetch("/api/plans", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ day: snapshot.day, revision: snapshot.revision, items }),
    });
    const result = await response.json();
    if (response.status === 409) {
      await loadDay(snapshot.day);
      setStatus(planStatus, "Данные изменились. Проверьте актуальный список и подготовьте план заново.", true);
    } else if (result.errors?.length) {
      setStatus(planStatus, result.errors.map(planErrorMessage).join(" "), true);
    } else if (response.ok) {
      setStatus(planStatus);
      renderProposal(result);
    } else {
      setStatus(planStatus, "Не удалось подготовить предложение.", true);
    }
  } catch {
    setStatus(planStatus, "Не удалось получить ответ сервера.", true);
  } finally {
    setBusy(false);
  }
});

async function decide(action) {
  if (busy || !proposal) return;
  const day = proposal.day;
  setBusy(true);
  try {
    const response = await fetch(`/api/plans/${proposal.id}/${action}`, { method: "POST" });
    if (!response.ok) throw new Error("decision request failed");
    const result = await response.json();
    await loadDay(day);
    renderProposal(result);
    if (result.replan_run_id && snapshot?.day === day) {
      void loadRuns(day, result.replan_run_id, true);
    }
  } catch {
    setStatus(decisionStatus, "Не удалось получить ответ сервера. Повторите запрос для уточнения статуса.", true);
  } finally {
    setBusy(false);
  }
}

confirmButton.addEventListener("click", () => void decide("confirm"));
rejectButton.addEventListener("click", () => void decide("reject"));
document.addEventListener("DOMContentLoaded", () => void loadDay());
