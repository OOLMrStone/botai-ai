"use strict";

const byId = (id) => document.getElementById(id);
const ui = Object.fromEntries([
  "previous", "case", "next", "count", "page-prev", "page-next", "pages", "zoom-out",
  "zoom-fit", "zoom-in", "viewer", "photo", "status", "edit", "editor", "reading",
  "lines", "source", "feedback", "save", "approve", "ref-title", "mode-link",
  "verdict-form", "choices", "yes", "almost", "no", "comment", "save-verdict",
  "astra-review", "astra-summary", "astra-content",
].map((id) => [id, byId(id)]));
const params = new URLSearchParams(location.search);
const deepseek = params.get("mode") === "deepseek";
const endpoint = deepseek ? "/api/deepseek" : "/api/cases";
const labels = deepseek
  ? {new: "Без вердикта", yes: "Верно", almost: "Почти", no: "С ошибкой"}
  : {new: "Черновик", edited: "Исправлен", approved: "Одобрен"};
let cases = [];
let current = null;
let page = 0;
let zoom = 1;
let pending = false;
let dirty = false;
let renderError = false;
let inputTimer;

async function request(path, options) {
  const response = await fetch(path, options);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Запрос не выполнен");
  return payload;
}

function feedback(message, error = false) {
  ui.feedback.textContent = message;
  ui.feedback.classList.toggle("error", error);
}

function displayPhoto() {
  if (!current) return;
  const filename = current.photos[page];
  const photoRoute = deepseek ? "deepseek-photo" : "photo";
  ui.photo.src = `/${photoRoute}/${current.id}/${filename}`;
  ui.photo.alt = `Работа ${current.id}, страница ${page + 1}`;
  ui.pages.textContent = `${page + 1} / ${current.photos.length}`;
  ui["page-prev"].disabled = page === 0;
  ui["page-next"].disabled = page + 1 >= current.photos.length;
}

function sizePhoto() {
  const style = getComputedStyle(ui.viewer);
  const width = ui.viewer.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  ui.photo.style.width = `${Math.max(100, width * zoom)}px`;
  ui["zoom-fit"].textContent = `${Math.round(zoom * 100)}%`;
  ui["zoom-out"].disabled = zoom <= 0.5;
  ui["zoom-in"].disabled = zoom >= 3;
}

function draftLines() {
  return ui.source.value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
}

function selectedVerdict() {
  return ui["verdict-form"].elements.verdict.value;
}

function previewLine(line) {
  if (/(?<!\\)(?:\$|\\[()[\]])/.test(line)) return line;
  // Keep labels, Cyrillic prose and drawn brackets outside bare TeX.
  return line.split(/(\[[А-Яа-яЁё][^\\]*?(?=\\)|[А-Яа-яЁё]+[.,:;)]?|[⎡⎢⎣]|^(?:[IVX]+\.|№\s*\d+\.)\s*)/u)
    .map((part) => {
      if (!/\\[a-zA-Z]+|[A-Za-z][_^]|\d[_^]/.test(part) || /[А-Яа-яЁё]/.test(part)) return part;
      const [, before, expression, after] = part.match(/^(\s*[,;:.!?]?\s*)(.*?)(\s*[,;:.!?]?\s*)$/u);
      return `${before}\\(${expression}\\)${after}`;
    }).join("");
}

function typeset(element, errorCallback) {
  renderMathInElement(element, {
    delimiters: [
      {left: "$$", right: "$$", display: true},
      {left: "$", right: "$", display: false},
      {left: "\\(", right: "\\)", display: false},
      {left: "\\[", right: "\\]", display: true},
    ],
    trust: false,
    throwOnError: true,
    errorCallback,
  });
}

function renderAstra(astra) {
  const details = ui["astra-review"];
  const content = ui["astra-content"];
  details.hidden = !astra;
  details.open = false;
  content.replaceChildren();
  if (!astra) return;
  ui["astra-summary"].textContent = astra.calibrated
    ? "Комментарии Astra · перепроверено"
    : "Комментарии Astra · первичная проверка";

  const summary = document.createElement("p");
  summary.textContent = {
    pass: "Astra не нашла существенных расхождений.",
    almost: "Astra сочла распознавание близким к верному.",
    fail: "Astra отметила существенные расхождения.",
    needs_review: "Astra оставила спорный фрагмент для ручной проверки.",
  }[astra.verdict] || "";
  content.append(summary);

  for (const [title, entries] of [
    ["Что Astra сочла существенным", astra.material_mismatches],
    ["Мелкие замечания · не влияют на вердикт", astra.minor_notes],
    ["Вопросы к эталону", astra.reference_corrections],
  ]) {
    if (!entries?.length) continue;
    const heading = document.createElement("h3");
    heading.textContent = title;
    const list = document.createElement("ul");
    for (const entry of entries) {
      const item = document.createElement("li");
      if (typeof entry === "string") {
        item.textContent = entry;
      } else {
        for (const [label, value] of [
          ["", entry.id || entry.line || entry.fragment],
          ["На фото", entry.visible],
          ["DeepSeek", entry.actual_ocr || entry.ocr],
          ["В эталоне", entry.approved_reference || entry.reference],
          ["Пояснение", entry.issue || entry.difference || entry.note || entry.photo_basis || entry.basis],
        ]) {
          if (!value) continue;
          const row = document.createElement(label ? "div" : "span");
          if (label) row.textContent = label + " · " + value;
          else {
            row.className = "astra-line";
            row.textContent = value === "missing" ? "Пропуск" : value.replace(/^l(\d+)$/, "Строка $1");
          }
          item.append(row);
        }
      }
      if (typeof renderMathInElement === "function") typeset(item);
      list.append(item);
    }
    content.append(heading, list);
  }
}

function render() {
  renderError = false;
  const lines = deepseek ? current?.lines || [] : draftLines();
  const rows = lines.map((line) => {
    const item = document.createElement("li");
    const content = document.createElement("div");
    content.className = "line-content";
    content.textContent = previewLine(line);
    item.append(content);
    if (typeof renderMathInElement === "function") {
      typeset(content, () => {renderError = true; content.classList.add("math-error");});
      if ([...content.childNodes].some((node) => node.nodeType === Node.TEXT_NODE
          && /(?<!\\)(?:\$|\\[()[\]])/.test(node.nodeValue))) {
        renderError = true;
        content.classList.add("math-error");
      }
    } else {
      renderError = true;
    }
    return item;
  });
  ui.lines.replaceChildren(...rows);
  updateControls();
}

function updateControls() {
  const index = cases.findIndex((item) => item.id === current?.id);
  ui.case.disabled = pending;
  ui.previous.disabled = pending || index <= 0;
  ui.next.disabled = pending || index < 0 || index >= cases.length - 1;
  ui.edit.disabled = pending || !current;
  ui.save.disabled = pending || !dirty || !draftLines().length;
  ui.approve.disabled = pending || !current || !draftLines().length || renderError
    || (current.status === "approved" && !dirty);
  ui.approve.title = renderError ? "Исправьте выделенные формулы перед одобрением" : "";
  if (deepseek) {
    ui.choices.disabled = pending || !current;
    ui.comment.disabled = pending || !current;
    ui["save-verdict"].disabled = pending || !current || !dirty || !selectedVerdict();
    const reviewed = cases.filter((item) => item.status !== "new").length;
    ui.count.textContent = `${reviewed} из ${cases.length} оценено`;
  } else {
    const approved = cases.filter((item) => item.status === "approved").length;
    ui.count.textContent = `${approved} из ${cases.length} одобрено`;
  }
  if (current) {
    ui.status.textContent = dirty ? "Есть правки" : labels[current.status];
    ui.status.classList.toggle("approved", !dirty && ["approved", "yes"].includes(current.status));
    ui.status.classList.toggle("almost", !dirty && current.status === "almost");
    ui.status.classList.toggle("rejected", !dirty && current.status === "no");
  }
}

function setEditor(open) {
  ui.editor.hidden = !open;
  ui.save.hidden = !open;
  ui.edit.setAttribute("aria-expanded", String(open));
  ui.edit.textContent = open ? "Скрыть редактор" : "Редактировать";
  if (open) ui.source.focus();
}

async function openCase(id) {
  if (pending || id === current?.id) return;
  if (dirty && !window.confirm("В этой работе есть несохранённые правки. Перейти к другой?")) {
    ui.case.value = current.id;
    return;
  }
  pending = true;
  ui.source.disabled = true;
  updateControls();
  try {
    const data = await request(`${endpoint}/${id}`);
    clearTimeout(inputTimer);
    current = data;
    dirty = false;
    page = 0;
    ui.case.value = id;
    params.set("case", id);
    history.replaceState(null, "", `?${params}`);
    const otherMode = new URLSearchParams({case: id});
    if (!deepseek) otherMode.set("mode", "deepseek");
    ui["mode-link"].href = `/?${otherMode}`;
    if (deepseek) {
      ui.yes.checked = data.verdict === "yes";
      ui.almost.checked = data.verdict === "almost";
      ui.no.checked = data.verdict === "no";
      ui.comment.value = data.comment;
      renderAstra(data.astra);
    } else {
      ui.source.value = data.lines.join("\n");
    }
    ui.reading.scrollTop = 0;
    ui.viewer.scrollTop = 0;
    if (!deepseek) setEditor(false);
    displayPhoto();
    render();
    feedback("");
  } catch (error) {
    if (current) ui.case.value = current.id;
    feedback(error.message, true);
  } finally {
    ui.source.disabled = false;
    pending = false;
    updateControls();
  }
}

async function save(approve) {
  if (pending || !current) return;
  if (!deepseek) render();
  if (!deepseek && approve && renderError) {
    feedback("Исправьте выделенные формулы перед одобрением.", true);
    return;
  }
  pending = true;
  ui.source.disabled = true;
  updateControls();
  try {
    const review = deepseek
      ? {verdict: selectedVerdict(), comment: ui.comment.value}
      : {lines: draftLines(), approve};
    current = await request(`${endpoint}/${current.id}`, {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({...review, revision: current.revision}),
    });
    cases.find((item) => item.id === current.id).status = current.status;
    if (deepseek) {
      ui.comment.value = current.comment;
    } else {
      ui.source.value = current.lines.join("\n");
    }
    dirty = false;
    feedback(deepseek ? "Вердикт сохранён" : approve ? `Работа ${current.id} одобрена` : "Черновик сохранён");
  } catch (error) {
    feedback(error.message, true);
  } finally {
    ui.source.disabled = false;
    pending = false;
    updateControls();
  }
}

ui.case.addEventListener("change", () => openCase(ui.case.value));
for (const [direction, delta] of [["previous", -1], ["next", 1]]) {
  ui[direction].addEventListener("click", () => {
    const target = cases[cases.findIndex((item) => item.id === current?.id) + delta];
    if (target) void openCase(target.id);
  });
}
ui["page-prev"].addEventListener("click", () => {page -= 1; displayPhoto();});
ui["page-next"].addEventListener("click", () => {page += 1; displayPhoto();});
ui["zoom-out"].addEventListener("click", () => {zoom = Math.max(0.5, zoom - 0.25); sizePhoto();});
ui["zoom-in"].addEventListener("click", () => {zoom = Math.min(3, zoom + 0.25); sizePhoto();});
ui["zoom-fit"].addEventListener("click", () => {zoom = 1; sizePhoto();});
ui.photo.addEventListener("error", () => feedback("Не удалось открыть страницу решения.", true));
ui.edit.addEventListener("click", () => setEditor(ui.editor.hidden));
ui.source.addEventListener("input", () => {
  dirty = ui.source.value !== current.lines.join("\n");
  clearTimeout(inputTimer);
  inputTimer = setTimeout(render, 110);
  updateControls();
});
ui.approve.addEventListener("click", () => save(true));
ui.save.addEventListener("click", () => save(false));
ui["verdict-form"].addEventListener("input", () => {
  dirty = selectedVerdict() !== (current.verdict || "") || ui.comment.value !== current.comment;
  updateControls();
});
ui["verdict-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  if (dirty && selectedVerdict()) void save();
});
new ResizeObserver(sizePhoto).observe(ui.viewer);
window.addEventListener("beforeunload", (event) => {
  if (dirty) {event.preventDefault(); event.returnValue = "";}
});

(async () => {
  if (deepseek) {
    ui["ref-title"].textContent = "Распознавание DeepSeek";
    ui["mode-link"].textContent = "Эталоны OCR";
    ui["mode-link"].href = "/";
    ui.edit.hidden = ui.approve.hidden = true;
    ui["verdict-form"].hidden = ui["save-verdict"].hidden = false;
    ui.status.textContent = labels.new;
  }
  updateControls();
  try {
    cases = await request(endpoint);
    ui.case.replaceChildren(...cases.map(({id}) => new Option(id, id)));
    const requested = params.get("case");
    const target = cases.find((item) => item.id === requested)
      || cases.find((item) => deepseek ? item.status === "new" : item.id === "13.3.2") || cases[0];
    if (target) await openCase(target.id);
  } catch (error) {
    feedback(error.message, true);
  }
})();
