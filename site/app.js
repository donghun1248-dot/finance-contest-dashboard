"use strict";

const feed = window.contestFeed || { contests: [], sources: [] };
const entries = document.querySelector("#entries");
const query = document.querySelector("#query");
const category = document.querySelector("#category");
const sort = document.querySelector("#sort");
const days = 86_400_000;
const koreanClock = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul", dateStyle: "short", timeStyle: "short",
});
const dayClock = new Intl.DateTimeFormat("en", {
  timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit",
});
const parts = Object.fromEntries(dayClock.formatToParts(new Date()).map(({type, value}) => [type, value]));
const today = [parts.year, parts.month, parts.day].join("-");
let view = "all";
let saved = new Set();
try {
  const stored = JSON.parse(localStorage.getItem("finance-contests-saved") || "[]");
  if (Array.isArray(stored)) saved = new Set(stored);
} catch {
  // Storage may be disabled for local files. The current page still supports saving.
}

function node(tag, style, text) {
  const value = document.createElement(tag);
  if (style) value.className = style;
  if (text) value.textContent = text;
  return value;
}

function link(url, text) {
  const value = node("a", "", text);
  try {
    const address = new URL(url);
    if (["https:", "http:"].includes(address.protocol)) value.href = address.href;
  } catch {
    return value;
  }
  value.target = "_blank";
  value.rel = "noopener noreferrer";
  return value;
}

function until(date) {
  return date ? Math.round((Date.parse(date) - Date.parse(today)) / days) : null;
}

function state(contest) {
  if (contest.watch) return "watch";
  if (contest.deadline && contest.deadline < today) return "closed";
  if (contest.opens && contest.opens > today) return "scheduled";
  return contest.deadline && !contest.needsReview ? "open" : "review";
}

function matchesView(contest, selected) {
  const status = state(contest);
  if (selected === "all") return status !== "closed";
  if (selected === "saved") return saved.has(contest.id);
  if (selected === "soon") return status === "open" && until(contest.deadline) <= 7;
  return status === selected;
}

function dateLabel(date) {
  return date ? date.replaceAll("-", ".") : "";
}

function deadlineInfo(contest) {
  const status = state(contest);
  if (status === "watch") return ["공고 대기", "다음 회차", false];
  if (status === "review") return ["원문 확인", dateLabel(contest.deadline) || "일정 미확인", false];
  if (status === "closed") return ["마감", dateLabel(contest.deadline), false];
  if (status === "scheduled") return ["접수 예정", dateLabel(contest.opens), false];
  const remaining = until(contest.deadline);
  return [remaining === 0 ? "D-day" : "D-" + remaining, dateLabel(contest.deadline), remaining <= 7];
}

function renderCard(contest) {
  const article = node("article", "entry");
  const main = node("div", "entry-main");
  const copy = node("div");
  const tags = node("div", "tags");
  for (const name of contest.categories) tags.append(node("span", "tag", name));
  const provenance = contest.watch ? "지난 회차" : contest.official ? "공식 공고" : "수집 공고";
  tags.append(node("span", contest.official ? "tag official" : "tag", provenance));
  const title = node("h3");
  title.append(link(contest.url, contest.title + " ↗"));
  copy.append(tags, title, node("p", "metadata", [contest.organizer, contest.team, contest.source].filter(Boolean).join(" · ")));
  const [label, date, urgent] = deadlineInfo(contest);
  const deadline = node("div", urgent ? "deadline urgent" : "deadline");
  deadline.append(node("strong", "", label), node("span", "", date));
  const save = node("button", "save", saved.has(contest.id) ? "★" : "☆");
  save.type = "button";
  save.setAttribute("aria-label", contest.title + " 저장");
  save.setAttribute("aria-pressed", saved.has(contest.id));
  save.addEventListener("click", () => {
    if (saved.has(contest.id)) saved.delete(contest.id);
    else saved.add(contest.id);
    try { localStorage.setItem("finance-contests-saved", JSON.stringify([...saved])); } catch {}
    if (view === "saved") render();
    else {
      save.textContent = saved.has(contest.id) ? "★" : "☆";
      save.setAttribute("aria-pressed", saved.has(contest.id));
    }
  });
  main.append(copy, deadline, save);
  article.append(main);

  const details = node("details");
  const info = node("dl");
  const period = contest.opens || contest.deadline
    ? [dateLabel(contest.opens), dateLabel(contest.deadline)].filter(Boolean).join(" ~ ")
    : "원문 확인";
  for (const [key, value] of [
    ["접수 일정", contest.watch ? "다음 회차 공고 대기" : period],
    ["참가 자격", contest.eligibility || "원문 확인"],
    ["참가 형태", contest.team || "원문 확인"],
    ["제출물", contest.deliverable || "원문 확인"],
    ["참고", contest.note],
  ]) {
    if (value) info.append(node("dt", "", key), node("dd", "", value));
  }
  details.append(node("summary", "", "참가 조건 · 제출물"), info);
  article.append(details);
  return article;
}

function render() {
  const needle = query.value.trim().toLocaleLowerCase("ko");
  const displayed = feed.contests.filter(contest => (
    matchesView(contest, view) &&
    (!category.value || contest.categories.includes(category.value)) &&
    (!needle || [contest.title, contest.organizer, contest.source, ...contest.categories]
      .join(" ").toLocaleLowerCase("ko").includes(needle))
  ));
  const ranks = { open: 0, scheduled: 1, review: 2, watch: 3, closed: 4 };
  displayed.sort((left, right) => {
    if (sort.value === "recent") {
      return (right.published || "").localeCompare(left.published || "") ||
        left.title.localeCompare(right.title, "ko");
    }
    return ranks[state(left)] - ranks[state(right)] ||
      (left.deadline || "9999").localeCompare(right.deadline || "9999") ||
      left.title.localeCompare(right.title, "ko");
  });

  document.querySelector("#results").textContent = displayed.length + "건";
  entries.replaceChildren(...displayed.map(renderCard));
  if (!displayed.length) entries.append(node("p", "empty", view === "saved"
    ? "저장한 공모전이 없습니다. 관심 있는 공고에서 별을 눌러 저장하세요."
    : "조건에 맞는 공모전이 없습니다."));
}

for (const target of ["open", "soon", "watch"]) {
  document.querySelector("#count-" + target).textContent =
    feed.contests.filter(contest => matchesView(contest, target)).length;
}
const categories = new Set(feed.contests.flatMap(contest => contest.categories));
for (const name of [...categories].sort((a, b) => a.localeCompare(b, "ko"))) {
  category.add(new Option(name, name));
}
for (const control of document.querySelectorAll("[data-view]")) {
  control.addEventListener("click", () => {
    view = control.dataset.view;
    for (const pill of document.querySelectorAll("#views button")) {
      pill.setAttribute("aria-pressed", pill.dataset.view === view);
    }
    render();
    if (control.classList.contains("metric")) document.querySelector("#contests").scrollIntoView();
  });
}
query.addEventListener("input", render);
category.addEventListener("change", render);
sort.addEventListener("change", render);

const checked = feed.checkedAt && new Date(feed.checkedAt);
document.querySelector("#updated").textContent = checked
  ? "최근 자동 확인 " + koreanClock.format(checked)
  : feed.reviewedOn ? "공식 공고 확인 " + dateLabel(feed.reviewedOn) : "공고 데이터 없음";

const sources = document.querySelector("#source-list");
const manualSources = feed.sources.filter(source => source.state === "manual").length;
document.querySelector("#source-count").textContent =
  "자동 수집 " + (feed.sources.length - manualSources) + "곳 · 공고 원문 참고 " + manualSources + "곳";
const labels = { ready: "자동 확인 성공", failed: "최근 자동 확인 실패", pending: "첫 자동 확인 대기" };
for (const group of ["공모전 플랫폼", "증권사·금융사", "재단", "기관·협회"]) {
  const members = feed.sources.filter(source => (source.group || "기관·협회") === group);
  if (!members.length) continue;
  const list = node("div", "source-grid");
  for (const source of members) {
    const item = node("div", "source");
    item.append(link(source.url, source.name + " ↗"));
    if (source.scope) item.append(node("p", "", source.scope));
    item.append(node("p", "source-status", labels[source.state] || "원문 참고"));
    if (source.lastSuccess) item.append(node("p", "", "마지막 성공 " + koreanClock.format(new Date(source.lastSuccess))));
    list.append(item);
  }
  const section = node("section", "source-group");
  section.append(node("h3", "", group), list);
  sources.append(section);
}
render();
