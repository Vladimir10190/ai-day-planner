const dayInput = document.querySelector("#day");
const taskList = document.querySelector("#tasks");
const eventList = document.querySelector("#events");
const form = document.querySelector("#task-form");
const fields = document.querySelector("#task-fields");
const formStatus = document.querySelector("#form-status");
const pageStatus = document.querySelector("#page-status");
const priorityNames = { urgent: "срочный", high: "высокий", normal: "обычный", low: "низкий" };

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

function renderDay(data) {
  dayInput.value = data.day;
  taskList.replaceChildren(...data.tasks.map(task => {
    const item = document.createElement("li");
    const details = `${task.duration_minutes} мин · ${priorityNames[task.priority]} · до ${task.due_time}`;
    item.append(label("strong", task.title), label("span", details, "meta"));
    return item;
  }));
  eventList.replaceChildren(...data.events.map(event => {
    const item = document.createElement("li");
    const time = label("span", `${event.start_time}–${event.end_time}`, "event-time");
    const details = document.createElement("div");
    details.append(label("strong", event.title), label("span", "Фиксированное событие", "meta"));
    item.append(time, details);
    return item;
  }));

  if (!data.tasks.length) taskList.append(label("li", "На этот день задач пока нет.", "empty"));
  if (!data.events.length) eventList.append(label("li", "На этот день нет занятых интервалов.", "empty"));
}

async function loadDay(day = "") {
  dayInput.disabled = true;
  fields.disabled = true;
  setStatus(pageStatus, "Загружаем день…");
  taskList.replaceChildren();
  eventList.replaceChildren();
  try {
    const query = day ? `?${new URLSearchParams({ day })}` : "";
    const response = await fetch(`/api/day${query}`);
    if (!response.ok) throw new Error("day request failed");
    renderDay(await response.json());
    fields.disabled = false;
    setStatus(pageStatus);
  } catch {
    setStatus(pageStatus, "Не удалось загрузить день. Выберите дату снова или обновите страницу.", true);
  } finally {
    dayInput.disabled = false;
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

  fields.disabled = true;
  dayInput.disabled = true;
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
      fields.disabled = false;
      return;
    }
    form.reset();
    setStatus(formStatus, "Задача сохранена.");
    await loadDay(task.day);
    if (!fields.disabled) form.elements.title.focus();
  } catch {
    setStatus(formStatus, "Не удалось получить ответ сервера. Обновите список перед повторной отправкой.", true);
    fields.disabled = false;
  } finally {
    dayInput.disabled = false;
  }
});

void loadDay();
