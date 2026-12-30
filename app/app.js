/* 个人任务看板 - 前端逻辑（原生 JS，无框架） */
(function () {
  "use strict";

  var state = {
    statuses: [],
    statusDescriptions: {}, // 状态名 -> 说明文字（可在状态管理中编辑）
    statusColors: {},       // 状态名 -> 自定义主题色（#rrggbb，空表示默认色）
    priorities: [],         // 优先级选项（可在状态管理中配置）
    priorityColors: {},     // 优先级名 -> 主题色
    tasks: [],
    logs: [],
    view: "board",   // board | archive | logs
    search: "",
    filtersOpen: false, filterStatuses: [], filterPriorities: [], incomplete: false, dueFrom: "", dueTo: "",
    dueFilter: "all",   // 看板任务期限筛选：all | overdue | notDue
    logTypes: [],       // 日志类型多选：已选中的类型键，默认全选（见 ALL_LOG_TYPES）
    logRange: "all",    // 日志时间范围：all | today | 7d | 30d
    logKeyword: "",     // 日志变更内容关键词
    expandedCols: {} // 单列模式下已展开的栏目（按状态名）
  };

  // 自动更新：定时轮询服务端的修订标记，仅在有变化时才重新拉取并渲染
  var POLL_INTERVAL = 3000; // 轮询间隔（毫秒）
  var lastRev = null;       // 最近一次已知的数据修订标记
  var pollBusy = false;     // 轮询请求进行中标志，避免请求重叠
  var lastToday = "";

  var STATUS_COLORS = ["#667085", "#2f6fed", "#d97706", "#16a34a", "#7c3aed", "#db2777", "#0891b2", "#ca8a04"];
  var PROTECTED_STATUSES = ["待处理", "进行中", "已完成"]; // 核心状态：不可重命名、不可删除
  var COMPLETED_STATUS = "已完成";
  var LOG_TYPE_META = {
    create: { label: "新增", cls: "t-create" },
    view: { label: "查看", cls: "t-view" },
    update: { label: "修改", cls: "t-update" },
    archive: { label: "归档", cls: "t-archive" },
    restore: { label: "恢复", cls: "t-restore" },
    progress: { label: "进展", cls: "t-update" },
    delete: { label: "删除", cls: "t-delete" }
  };
  var FIELD_LABEL = { title: "标题", workspace: "项目/工作区", goal: "目标", note: "备注", status: "状态", priority: "优先级", dueDate: "截止日期" };
  // 日志类型全集（顺序即下拉中的展示顺序），"全部类型" 作为第一项表示全选
  var ALL_LOG_TYPES = Object.keys(LOG_TYPE_META);
  state.logTypes = ALL_LOG_TYPES.slice();
  var LOG_RANGES = [
    ["all", "全部时间"],
    ["today", "今天"],
    ["7d", "最近 7 天"],
    ["30d", "最近 30 天"]
  ];

  // ---------- 基础工具 ----------

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function nl2br(value) {
    return esc(value).replace(/\n/g, "<br>");
  }

  function oneLine(value) {
    return esc(String(value == null ? "" : value).replace(/\s*\n\s*/g, " "));
  }

  function pad(n) { return n < 10 ? "0" + n : "" + n; }

  function localDateStr(d) {
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }

  function todayDateStr() {
    return localDateStr(new Date());
  }

  function quickDueDate(offsetDays) {
    // 快捷选项均包含当天：当天=+0，3日内=+2，一周内=+6
    var d = new Date();
    d.setHours(12, 0, 0, 0);
    d.setDate(d.getDate() + offsetDays);
    return localDateStr(d);
  }

  function isTaskOverdue(task) {
    // 已完成任务不再计逾期；截止当天不算逾期，过了当天 24 点（日期早于今天）才逾期
    return !!(task && task.dueDate && task.status !== COMPLETED_STATUS &&
      task.dueDate < todayDateStr());
  }

  function isProtectedStatus(name) {
    return PROTECTED_STATUSES.indexOf(name) >= 0;
  }

  function fmtShort(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    return pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function fmtFull(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) +
      " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }

  function colorFor(index) {
    return STATUS_COLORS[index % STATUS_COLORS.length];
  }

  // 状态主题色：优先使用自定义色，未设置时按状态顺序取默认色
  function statusColor(name, index) {
    return state.statusColors[name] || colorFor(index < 0 ? 0 : index);
  }

  // 优先级主题色：优先使用自定义色，未设置时按选项顺序取默认色
  function priorityColor(name, index) {
    return state.priorityColors[name] || colorFor(index < 0 ? 0 : index);
  }

  function val(id) {
    var el = document.getElementById(id);
    return el ? el.value : "";
  }

  function taskById(id) {
    for (var i = 0; i < state.tasks.length; i++) {
      if (state.tasks[i].id === id) return state.tasks[i];
    }
    return null;
  }

  function matchSearch(task) {
    if (!state.search) return true;
    return (task.title || "").toLowerCase().indexOf(state.search.toLowerCase()) >= 0;
  }

  var filterResultKey = "", filterIds = null, filterRequest = 0;
  function filterKey() {
    var q = new URLSearchParams();
    state.filterStatuses.forEach(function (v) { q.append("status", v); });
    if (state.incomplete) q.append("exclude_status", COMPLETED_STATUS);
    state.filterPriorities.forEach(function (v) { q.append("priority", v); });
    if (state.dueFrom) q.set("due_from", state.dueFrom);
    if (state.dueTo) q.set("due_to", state.dueTo);
    if (state.dueFilter !== "all") q.set("due_filter", state.dueFilter === "notDue" ? "not_overdue" : "overdue");
    return q.toString();
  }
  function fetchFilters(force) {
    var key = filterKey();
    if (!force && key === filterResultKey) return;
    filterResultKey = key;
    var request = ++filterRequest;
    filterIds = null;
    if (!key) return;
    api("/api/state?matches_only=1&" + key).then(function (result) {
      if (request !== filterRequest) return;
      if (!Array.isArray(result.matchedTaskIds)) throw new Error("筛选结果缺少 matchedTaskIds");
      filterIds = new Set(result.matchedTaskIds);
      render();
    }).catch(function (err) {
      if (request !== filterRequest) return;
      filterResultKey = null;
      filterIds = null;
      toast(err.message, true);
    });
  }
  function matchExtraFilters(task) {
    return filterResultKey === "" || !!filterIds && filterIds.has(task.id);
  }

  function renderExtraFilters() {
    var panel = document.getElementById("extraFilters");
    var toggle = document.getElementById("filterToggle");
    panel.toggleAttribute("inert", !state.filtersOpen);
    toggle.setAttribute("aria-expanded", String(state.filtersOpen));
    var count = Number(state.incomplete || state.filterStatuses.length > 0) +
      Number(state.filterPriorities.length > 0) + Number(!!(state.dueFrom || state.dueTo));
    document.getElementById("filterCount").textContent = count ? String(count) : "";
    toggle.title = (state.filtersOpen ? "收起" : "展开") + "更多筛选" + (count ? "（已启用 " + count + " 项）" : "");
    toggle.setAttribute("aria-label", toggle.title);
    function chip(label, action, value, active) {
      return '<button type="button" class="filter-chip' + (active ? ' active' : '') +
        '" data-action="' + action + '" data-value="' + esc(value) + '" aria-pressed="' + active + '">' + esc(label) + '</button>';
    }
    document.getElementById("filterContent").innerHTML = '<div class="extra-filter-row"><span class="board-filter-name">任务状态</span>' +
      chip("全部", "filter-status-all", "", !state.filterStatuses.length && !state.incomplete) +
      chip("未完成", "filter-incomplete", "", state.incomplete) +
      state.statuses.map(function (v) { return chip(v, "filter-status", v, state.filterStatuses.indexOf(v) >= 0); }).join("") +
      '</div><div class="extra-filter-row"><span class="board-filter-name">优先级</span>' +
      chip("全部", "filter-priority-all", "", !state.filterPriorities.length) +
      state.priorities.concat([""]).map(function (v) { return chip(v || "未设置", "filter-priority", v, state.filterPriorities.indexOf(v) >= 0); }).join("") +
      '<button class="filter-reset" data-action="reset-filters">重置</button></div><div class="extra-filter-row"><span class="board-filter-name">截止日期</span>' +
      '<input type="date" aria-label="开始日期" data-filter-date="dueFrom" value="' + esc(state.dueFrom) + '"> 至 ' +
      '<input type="date" aria-label="结束日期" data-filter-date="dueTo" value="' + esc(state.dueTo) + '"></div>';
  }

  function toggleFilterValue(list, value) {
    var index = list.indexOf(value);
    if (index < 0) list.push(value); else list.splice(index, 1);
  }

  document.addEventListener("change", function (ev) {
    var field = ev.target.getAttribute("data-filter-date");
    if (field === "dueFrom" || field === "dueTo") {
      var from = field === "dueFrom" ? ev.target.value : state.dueFrom;
      var to = field === "dueTo" ? ev.target.value : state.dueTo;
      if (from && to && from > to) { toast("开始日期不能晚于结束日期", true); renderExtraFilters(); return; }
      state[field] = ev.target.value;
      render();
    }
  });

  // ---------- 网络 ----------

  function api(path, method, body, extraHeaders) {
    var opts = { method: method || "GET" };
    if (opts.method !== "GET" || extraHeaders) {
      opts.headers = Object.assign({ "X-Board-Request": "1" }, extraHeaders || {});
    }
    if (body !== undefined) {
      opts.headers = opts.headers || {};
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) {
          var error = new Error((data && data.error) || ("请求失败（HTTP " + res.status + "）"));
          error.status = res.status;
          throw error;
        }
        return data;
      });
    });
  }

  function loadServerData() {
    return Promise.all([api("/api/state"), api("/api/logs"), api("/api/rev")]);
  }

  function applyServerData(results) {
    fetchFilters(true);
    state.statuses = results[0].statuses || [];
    state.boardOrder = results[0].boardOrder || state.statuses;
    state.statusDescriptions = results[0].statusDescriptions || {};
    state.statusColors = results[0].statusColors || {};
    state.priorities = results[0].priorities || [];
    state.priorityColors = results[0].priorityColors || {};
    state.tasks = results[0].tasks || [];
    state.logs = results[1].logs || [];
    if (results[2] && results[2].rev != null) lastRev = results[2].rev;
  }

  function refresh() {
    return loadServerData().then(function (results) {
      applyServerData(results);
      render();
    }).catch(function (err) {
      toast(err.message, true);
    });
  }

  var dataWarningShown = false;
  function syncFromServer() {
    // 数据不可用时只提示一次，保留当前页面。
    return loadServerData().then(function (results) {
      if (sorting) return;
      dataWarningShown = false;
      applyServerData(results);
      if (state.view === "logs" && document.getElementById("logsList")) {
        renderTabs();
        updateLogsList();
      } else {
        render();
      }
    }).catch(function (err) {
      if (err.status === 503 && !dataWarningShown) {
        dataWarningShown = true;
        toast(err.message, true);
      }
    });
  }

  function pollTick() {
    if (document.hidden || sorting || pollBusy) return;
    pollBusy = true;
    var today = todayDateStr();
    if (lastToday && today !== lastToday) {
      lastToday = today;
      fetchFilters(true);
      render();
    }
    api("/api/rev").then(function (result) {
      if (result && result.rev != null && result.rev !== lastRev) {
        return syncFromServer();
      }
    }).catch(function () { /* 静默忽略，下次轮询重试 */ })
      .then(function () { pollBusy = false; });
  }

  // ---------- 窗口置顶 ----------
  // 窗口能力由本机桌面壳提供；普通浏览器隐藏置顶按钮。

  var pinBusy = false;

  function renderPinButton(topmost) {
    var btn = document.getElementById("pinBtn");
    if (!btn) return;
    btn.classList.toggle("is-on", !!topmost);
    btn.setAttribute("aria-pressed", topmost ? "true" : "false");
    btn.title = topmost ? "取消窗口置顶" : "将窗口钉在最上层";
    var label = btn.querySelector(".pin-label");
    if (label) label.textContent = topmost ? "已置顶" : "置顶";
  }

  function syncPinState() {
    var btn = document.getElementById("pinBtn");
    if (!btn) return;
    var bridge = window.pywebview && window.pywebview.api;
    if (!bridge) { btn.hidden = true; return Promise.resolve(); }
    return bridge.get_state().then(function (res) {
      btn.hidden = !(res && res.supported);
      if (res && res.supported) renderPinButton(res.topmost);
    }).catch(function () { btn.hidden = true; });
  }

  function toggleTopmost() {
    var btn = document.getElementById("pinBtn");
    if (!btn || pinBusy) return;
    var next = !btn.classList.contains("is-on");
    pinBusy = true;
    btn.disabled = true;
    var bridge = window.pywebview && window.pywebview.api;
    Promise.resolve().then(function () {
      if (!bridge) throw new Error("桌面窗口尚未就绪");
      return bridge.set_topmost(next);
    }).then(function (res) {
      renderPinButton(res.topmost);
      toast(res.topmost ? "窗口已置顶" : "已取消置顶");
    }).catch(function (err) {
      toast(err.message, true);
      syncPinState();
    }).then(function () {
      pinBusy = false;
      btn.disabled = false;
    });
  }

  // ---------- Toast ----------

  function toast(message, isError, container) {
    var root = container || document.getElementById("toastRoot");
    var el = document.createElement("div");
    el.className = "toast" + (isError ? " toast-error" : "");
    el.textContent = message;
    root.appendChild(el);
    setTimeout(function () { el.classList.add("toast-hide"); }, 2600);
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 3300);
  }

  // ---------- 渲染 ----------

  function render() {
    renderTabs();
    syncBoardFilterBar();
    var main = document.getElementById("main");
    if (state.view === "archive") {
      main.innerHTML = renderArchive();
    } else if (state.view === "logs") {
      main.innerHTML = renderLogs();
    } else {
      main.innerHTML = renderBoard();
    }
  }

  function renderTabs() {
    var tabs = document.querySelectorAll(".tab");
    for (var i = 0; i < tabs.length; i++) {
      var el = tabs[i];
      el.classList.toggle("active", el.getAttribute("data-view") === state.view);
    }
    var active = state.tasks.filter(function (t) { return !t.archived; }).length;
    var archived = state.tasks.filter(function (t) { return t.archived; }).length;
    document.getElementById("countBoard").textContent = active;
    document.getElementById("countArchive").textContent = archived;
    document.getElementById("countLogs").textContent = state.logs.length;
  }

  function syncBoardFilterBar() {
    var bar = document.getElementById("boardFilterBar");
    if (!bar) return;
    bar.hidden = state.view !== "board";
    renderExtraFilters();
    fetchFilters(false);
    var buttons = bar.querySelectorAll("[data-due-filter]");
    for (var i = 0; i < buttons.length; i++) {
      var active = buttons[i].getAttribute("data-due-filter") === state.dueFilter;
      buttons[i].classList.toggle("active", active);
      buttons[i].setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  var sorting = false;

  function moveColumn(column, target, keyboard) {
    var board = column.parentNode;
    var previous = state.boardOrder;
    var order = previous.slice();
    var from = order.indexOf(column.dataset.status);
    var to = order.indexOf(target.dataset.status);
    if (from === to || from < 0 || to < 0) return;
    order.splice(to, 0, order.splice(from, 1)[0]);
    var next = column.nextSibling;
    board.insertBefore(column, from < to ? target.nextSibling : target);
    if (keyboard) column.querySelector(".sort-grip").focus();
    sorting = true;
    api("/api/statuses/order", "POST", { previous: previous, boardOrder: order })
      .then(function () {
        state.boardOrder = order;
        toast("状态排序已保存");
      }).catch(function (err) {
        board.insertBefore(column, next);
        toast("排序未保存：" + err.message, true);
        return refresh();
      }).finally(function () { sorting = false; });
  }

  document.addEventListener("keydown", function (ev) {
    if (!ev.target.matches(".sort-grip") || sorting) return;
    var step = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 }[ev.key];
    if (!step) return;
    ev.preventDefault();
    var column = ev.target.closest(".column");
    var target = step < 0 ? column.previousElementSibling : column.nextElementSibling;
    if (target) moveColumn(column, target, true);
  });

  document.addEventListener("pointerdown", function (ev) {
    var grip = ev.target.closest(".sort-grip");
    if (!grip || sorting || ev.button !== 0 || !ev.isPrimary) return;
    var column = grip.closest(".column");
    var board = column.parentNode;
    var ghost, target, frame;
    var x = ev.clientX, y = ev.clientY;
    sorting = true;
    grip.setPointerCapture(ev.pointerId);

    function highlight() {
      var hit = document.elementFromPoint(x, y);
      var item = hit && hit.closest(".column");
      if (target) target.classList.remove("sort-before", "sort-after");
      target = item && item.parentNode === board && item !== column ? item : null;
      if (target) {
        var after = column.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING;
        target.classList.add(after ? "sort-after" : "sort-before");
      }
    }

    function scrollEdge() {
      var rect = board.getBoundingClientRect();
      if (y >= rect.top && y <= rect.bottom) {
        var delta = y < rect.top + 36 ? -10 : y > rect.bottom - 36 ? 10 : 0;
        if (delta) {
          board.scrollTop += delta;
          highlight();
        }
      }
      frame = requestAnimationFrame(scrollEdge);
    }

    grip.onpointermove = function (e) {
      x = e.clientX;
      y = e.clientY;
      if (!ghost) {
        if (Math.hypot(x - ev.clientX, y - ev.clientY) < 5) return;
        ghost = column.querySelector(".column-head").cloneNode(true);
        ghost.classList.add("sort-ghost");
        ghost.setAttribute("aria-hidden", "true");
        document.body.appendChild(ghost);
        column.classList.add("sort-source");
        scrollEdge();
      }
      ghost.style.left = Math.min(x + 12, window.innerWidth - ghost.offsetWidth - 6) + "px";
      ghost.style.top = y - 22 + "px";
      highlight();
    };

    function finish(e) {
      cancelAnimationFrame(frame);
      document.removeEventListener("keydown", escape);
      grip.onpointermove = grip.onpointerup = grip.onpointercancel = grip.onlostpointercapture = null;
      if (grip.hasPointerCapture(ev.pointerId)) grip.releasePointerCapture(ev.pointerId);
      sorting = false;
      if (!ghost) return;
      ghost.remove();
      column.classList.remove("sort-source");
      if (target) target.classList.remove("sort-before", "sort-after");
      if (e.type === "pointerup" && target && column.isConnected) moveColumn(column, target);
    }
    function escape(e) { if (e.key === "Escape") finish(e); }
    document.addEventListener("keydown", escape);
    grip.onpointerup = grip.onpointercancel = grip.onlostpointercapture = finish;
  });

  function renderBoard() {
    var columns = (state.boardOrder || state.statuses).map(function (name) {
      var index = state.statuses.indexOf(name);
      var list = state.tasks.filter(function (t) {
        return !t.archived && t.status === name && matchSearch(t) && matchExtraFilters(t);
      }).sort(function (a, b) {
        return (b.updatedAt || "").localeCompare(a.updatedAt || "");
      });
      var cards = list.map(renderCard).join("");
      // 单列模式默认收起；搜索时自动展开，便于直接看到匹配结果
      var expanded = !!state.expandedCols[name] || !!state.search || state.dueFilter !== "all" || !!state.filterStatuses.length || !!state.filterPriorities.length || state.incomplete || !!state.dueFrom || !!state.dueTo;
      var expandBtn = list.length > 0
        ? '<button class="column-expand" data-action="toggle-column" aria-expanded="' + (expanded ? "true" : "false") + '">' +
          (expanded ? "收起" : "展开") + '</button>'
        : "";
      var body = cards
        ? '<div class="cards-fold"><div class="cards-fold-inner">' + cards + '</div></div>'
        : '<div class="empty-hint">暂无任务</div>';
      var desc = (state.statusDescriptions[name] || "").trim();
      var descHtml = desc
        ? '<div class="column-desc" title="' + esc(desc) + '">' + esc(oneLine(desc)) + '</div>'
        : "";
      return '<section class="column' + (expanded ? " expanded" : "") + '" data-status="' + esc(name) + '">' +
        '<header class="column-head">' +
        '<button class="sort-grip" title="拖动排序，或使用方向键移动" aria-label="移动状态 ' + esc(name) + '"></button>' +
        '<span class="dot" style="background:' + statusColor(name, index) + '"></span>' +
        '<span class="column-name" style="color:' + statusColor(name, index) + '">' + esc(name) + '</span>' +
        '<span class="column-count">' + list.length + '</span>' + expandBtn + '</header>' +
        descHtml +
        '<div class="column-body">' + body + '</div>' +
        '</section>';
    }).join("");
    var total = state.tasks.filter(function (t) { return !t.archived; }).length;
    var banner = total === 0
      ? '<div class="board-banner">还没有任务，点击右上角「＋ 新建任务」开始记录你的第一个任务。</div>'
      : "";
    return banner + '<div class="board">' + columns + '</div>';
  }

  function renderCard(task) {
    var goal = task.goal ? '<div class="card-goal">' + nl2br(task.goal) + '</div>' : "";
    var flag = task.note ? '<span class="mini-flag">有备注</span>' : "";
    var tags = "";
    if (task.dueDate) {
      var overdue = isTaskOverdue(task);
      var completed = task.status === COMPLETED_STATUS;
      tags += '<span class="due-pill' + (overdue ? " is-overdue" : (completed ? " is-completed" : "")) + '">' +
        (overdue ? "已逾期 " : "截止 ") + esc(task.dueDate) + '</span>';
    }
    if (task.priority) {
      var pcolor = priorityColor(task.priority, state.priorities.indexOf(task.priority));
      tags += '<span class="priority-pill" style="color:' + esc(pcolor) + ';background:' + esc(pcolor) + '14">' +
        esc(task.priority) + '</span>';
    }
    tags += flag;
    return '<article class="card" data-action="open-task" data-id="' + esc(task.id) + '">' +
      '<div class="card-title">' + esc(task.title) + '</div>' + goal +
      '<footer class="card-foot"><span>更新 ' + esc(fmtShort(task.updatedAt)) + '</span>' +
      '<span class="card-tags">' + tags + '</span></footer>' +
      '</article>';
  }

  function renderArchive() {
    var list = state.tasks.filter(function (t) {
      return t.archived && matchSearch(t);
    }).sort(function (a, b) {
      return (b.archivedAt || "").localeCompare(a.archivedAt || "");
    });
    if (!list.length) {
      return '<div class="empty-page">归档箱是空的。<br>任务归档后会出现在这里，可以随时查看或恢复。</div>';
    }
    return '<div class="archive-list">' + list.map(function (t) {
      return '<div class="archive-item">' +
        '<div class="archive-main" data-action="open-task" data-id="' + esc(t.id) + '">' +
        '<div class="archive-title">' + esc(t.title) + '</div>' +
        '<div class="archive-meta">状态：' + esc(t.status) + '　·　归档于 ' + esc(fmtFull(t.archivedAt)) + '</div>' +
        '</div>' +
        '<div class="archive-actions">' +
        '<button class="btn btn-sm" data-action="restore-task" data-id="' + esc(t.id) + '">恢复</button>' +
        '</div></div>';
    }).join("") + '</div>';
  }

  function logRangeStart() {
    // 当前时间范围筛选的起点（Date）；"全部时间" 返回 null
    var now = new Date();
    if (state.logRange === "today") {
      return new Date(now.getFullYear(), now.getMonth(), now.getDate());
    }
    if (state.logRange === "7d") return new Date(now.getTime() - 7 * 86400000);
    if (state.logRange === "30d") return new Date(now.getTime() - 30 * 86400000);
    return null;
  }

  function matchLogRange(log) {
    var start = logRangeStart();
    if (!start) return true;
    var at = new Date(log.at);
    return !isNaN(at.getTime()) && at >= start;
  }

  function logDetailText(log) {
    // 变更内容文本（关键词搜索用：修改前后的值 + 快照字段值）
    var parts = [];
    (log.changes || []).forEach(function (c) {
      parts.push(c.from || "");
      parts.push(c.to || "");
    });
    var snap = log.snapshot || {};
    parts.push(snap.title || "", snap.goal || "", snap.note || "", snap.status || "",
      snap.priority || "", snap.dueDate || "", snap.text || "");
    return parts.join("\n").toLowerCase();
  }

  function filteredLogs() {
    var kw = state.logKeyword.toLowerCase();
    return state.logs.filter(function (log) {
      if (state.logTypes.indexOf(log.type) < 0) return false;
      if (!matchLogRange(log)) return false;
      if (state.search) {
        var t = taskById(log.taskId);
        var title = t ? (t.title || "") : (log.taskTitle || "");
        if (title.toLowerCase().indexOf(state.search.toLowerCase()) < 0) return false;
      }
      if (kw && logDetailText(log).indexOf(kw) < 0) return false;
      return true;
    });
  }

  function logItemHtml(log) {
    var meta = LOG_TYPE_META[log.type] || { label: log.type, cls: "" };
    return '<div class="log-item">' +
      '<div class="log-head"><span class="log-type ' + meta.cls + '">' + esc(meta.label) + '</span>' +
      '<span class="log-time">' + esc(fmtFull(log.at)) + '</span></div>' +
      '<div class="log-body">' + logBody(log) + '</div></div>';
  }

  function logsListHtml(list) {
    if (!list.length) {
      return '<div class="empty-page">暂无符合条件的日志。<br>任务的每一次新增、修改、归档、恢复、删除都会记录在这里。</div>';
    }
    return list.map(logItemHtml).join("");
  }

  // ---------- 日志类型多选下拉 ----------

  function allLogTypesSelected() {
    return state.logTypes.length === ALL_LOG_TYPES.length;
  }

  function logTypeSummary() {
    if (allLogTypesSelected()) return "全部类型";
    if (!state.logTypes.length) return "未选择类型";
    return ALL_LOG_TYPES.filter(function (k) {
      return state.logTypes.indexOf(k) >= 0;
    }).map(function (k) {
      return LOG_TYPE_META[k].label;
    }).join("、");
  }

  function logTypeMenuHtml() {
    var items = [{ value: "", label: "全部类型", all: true }].concat(ALL_LOG_TYPES.map(function (k) {
      return { value: k, label: LOG_TYPE_META[k].label, all: false };
    }));
    return items.map(function (item) {
      var checked = item.all ? allLogTypesSelected() : state.logTypes.indexOf(item.value) >= 0;
      var attr = item.all ? ' data-logtype-all="1"' : ' data-logtype="' + esc(item.value) + '"';
      return '<label class="dropdown-item"><input type="checkbox"' + attr + (checked ? " checked" : "") +
        '><span>' + esc(item.label) + '</span></label>';
    }).join("");
  }

  function logTypeToggleHtml() {
    return '<div class="dropdown" id="logTypeDropdown">' +
      '<button type="button" class="dropdown-toggle" id="logTypeToggle" data-action="toggle-log-types" aria-expanded="false">' +
      '类型：<span id="logTypeLabel">' + esc(logTypeSummary()) + '</span><span class="caret">▾</span></button>' +
      '<div class="dropdown-menu" id="logTypeMenu" hidden>' + logTypeMenuHtml() + '</div>' +
      '</div>';
  }

  function setLogTypeMenu(open) {
    var menu = document.getElementById("logTypeMenu");
    var toggle = document.getElementById("logTypeToggle");
    if (!menu || !toggle) return;
    if (open) menu.removeAttribute("hidden"); else menu.setAttribute("hidden", "");
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
  }

  function closeLogTypeMenu() {
    setLogTypeMenu(false);
  }

  function toggleLogTypeMenu() {
    var menu = document.getElementById("logTypeMenu");
    if (menu) setLogTypeMenu(menu.hasAttribute("hidden"));
  }

  function syncLogTypeControl() {
    // 就地更新勾选状态与按钮文案，避免重建工具栏导致下拉被收起
    var menu = document.getElementById("logTypeMenu");
    if (menu) {
      var boxes = menu.querySelectorAll('input[type="checkbox"]');
      for (var i = 0; i < boxes.length; i++) {
        var box = boxes[i];
        if (box.hasAttribute("data-logtype-all")) box.checked = allLogTypesSelected();
        else box.checked = state.logTypes.indexOf(box.getAttribute("data-logtype")) >= 0;
      }
    }
    var label = document.getElementById("logTypeLabel");
    if (label) label.textContent = logTypeSummary();
  }

  function applyLogTypeChange(box) {
    // 「全部类型」：勾选即全选，取消即清空；单个类型按勾选增删
    if (box.hasAttribute("data-logtype-all")) {
      state.logTypes = box.checked ? ALL_LOG_TYPES.slice() : [];
    } else {
      var type = box.getAttribute("data-logtype");
      var idx = state.logTypes.indexOf(type);
      if (box.checked && idx < 0) state.logTypes.push(type);
      else if (!box.checked && idx >= 0) state.logTypes.splice(idx, 1);
    }
    syncLogTypeControl();
    updateLogsList();
  }

  function renderLogs() {
    var rangeOptions = LOG_RANGES.map(function (pair) {
      return '<option value="' + pair[0] + '"' + (state.logRange === pair[0] ? " selected" : "") + '>' +
        pair[1] + '</option>';
    }).join("");
    var list = filteredLogs();
    var toolbar = '<div class="logs-toolbar">' +
      logTypeToggleHtml() +
      '<label>时间：<select id="logTimeFilter">' + rangeOptions + '</select></label>' +
      '<input id="logKeywordFilter" type="text" placeholder="搜索变更内容…" value="' + esc(state.logKeyword) + '" autocomplete="off">' +
      '<span class="logs-count" id="logsCount">共 ' + list.length + ' 条</span>' +
      '<button class="btn btn-sm btn-danger-ghost" data-action="cleanup-logs">清理当前列表</button>' +
      '</div>';
    return '<div class="logs-wrap">' + toolbar +
      '<div class="logs-list" id="logsList">' + logsListHtml(list) + '</div></div>';
  }

  function updateLogsList() {
    // 只刷新列表与计数，避免筛选控件（尤其是关键词输入框）失焦
    var listEl = document.getElementById("logsList");
    var countEl = document.getElementById("logsCount");
    if (!listEl || !countEl) return;
    var list = filteredLogs();
    listEl.innerHTML = logsListHtml(list);
    countEl.textContent = "共 " + list.length + " 条";
  }

  function logBody(log) {
    var task = taskById(log.taskId);
    var titleHtml;
    if (task) {
      titleHtml = '<a class="log-task-link" data-action="open-task" data-id="' + esc(log.taskId) + '">' +
        esc(task.title) + '</a>';
    } else {
      titleHtml = '<span class="log-task-gone">' + esc(log.taskTitle || "未知任务") + '（已删除）</span>';
    }

    if (log.type === "create") {
      var snap = log.snapshot || {};
      var parts = [];
      if (snap.workspace) parts.push("项目/工作区：" + oneLine(snap.workspace));
      if (snap.goal) parts.push("目标：" + oneLine(snap.goal));
      if (snap.note) parts.push("备注：" + oneLine(snap.note));
      if (snap.dueDate) parts.push("截止日期：" + oneLine(snap.dueDate));
      parts.push("初始状态：" + esc(snap.status || ""));
      return "创建任务 " + titleHtml + '<div class="log-sub">' + parts.join("<br>") + '</div>';
    }
    if (log.type === "progress") {
      return "任务进展 " + titleHtml + '<div class="log-sub">' + nl2br((log.snapshot || {}).text || "") + "</div>";
    }
    if (log.type === "view") {
      return "查看任务 " + titleHtml;
    }
    if (log.type === "update") {
      var lines = (log.changes || []).map(function (c) {
        return (FIELD_LABEL[c.field] || c.field) + "：「" + oneLine(c.from) + "」→「" + oneLine(c.to) + "」";
      });
      return "修改任务 " + titleHtml + '<div class="log-sub">' + lines.join("<br>") + '</div>';
    }
    if (log.type === "archive") return "归档任务 " + titleHtml;
    if (log.type === "restore") return "恢复任务 " + titleHtml;
    if (log.type === "delete") return "删除任务 " + titleHtml;
    return titleHtml;
  }

  // ---------- 弹窗 ----------

  function openModal(html, noAnim) {
    var root = document.getElementById("modalRoot");
    root.innerHTML = '<div class="modal-overlay"><div class="modal' + (noAnim ? " no-anim" : "") + '">' +
      html + '</div></div>';
  }

  function closeModal() {
    document.getElementById("modalRoot").innerHTML = "";
  }

  // 优先级下拉选项（含“未设置”），新建 / 编辑 / 详情共用
  function priorityOptionsHtml(selected) {
    var picked = selected || "";
    return ['<option value=""' + (picked ? "" : " selected") + '>未设置</option>']
      .concat(state.priorities.map(function (p) {
        return '<option value="' + esc(p) + '"' + (p === picked ? " selected" : "") + '>' + esc(p) + '</option>';
      })).join("");
  }

  // 项目/工作区：汇总已有任务的路径作为候选，避免同一目录出现多种写法
  function workspaceOptionsHtml() {
    var seen = {};
    var list = [];
    state.tasks.forEach(function (t) {
      var path = t.workspace || "";
      if (path && !seen[path]) { seen[path] = true; list.push(path); }
    });
    list.sort(function (a, b) { return a.localeCompare(b, "zh-CN"); });
    return '<datalist id="workspaceList">' + list.map(function (path) {
      return '<option value="' + esc(path) + '"></option>';
    }).join("") + '</datalist>';
  }

  // 项目/工作区输入 + 两种目录选择：服务器（看板后端所在主机）与本机（当前前端电脑）
  function workspaceFieldHtml(inputId, value) {
    return '<label class="field"><span>项目/工作区</span>' +
      '<div class="path-picker">' +
      '<input id="' + inputId + '" type="text" list="workspaceList" value="' + esc(value || "") + '"' +
      ' placeholder="选择或填写目录（可选）" autocomplete="off">' +
      '<button type="button" class="btn btn-sm" data-action="browse-server-dir" data-input="' + inputId + '" title="浏览看板后端所在主机的目录">服务器…</button>' +
      '<button type="button" class="btn btn-sm" data-action="browse-local-dir" data-input="' + inputId + '" title="选择当前前端所在电脑的目录">本机…</button>' +
      '</div></label>';
  }

  function dueDateFieldHtml(inputId, value) {
    var due = value || "";
    var quick = [
      { label: "当天", days: 0 },
      { label: "3日内", days: 2 },
      { label: "一周内", days: 6 }
    ].map(function (item) {
      var active = due && due === quickDueDate(item.days);
      return '<button type="button" class="due-quick-btn' + (active ? " active" : "") +
        '" data-action="set-due-date" data-input="' + inputId + '" data-days="' + item.days +
        '" aria-pressed="' + (active ? "true" : "false") + '">' + item.label + '</button>';
    }).join("");
    return '<div class="field due-field"><label for="' + inputId + '">截止日期</label>' +
      '<div class="due-date-row"><input id="' + inputId + '" type="date" min="' + todayDateStr() +
      '" value="' + esc(due) + '">' +
      '<div class="due-quick" role="group" aria-label="截止日期快捷选项">' + quick + '</div></div>' +
      '<div class="field-hint">可选；3日内、一周内均含当天；截止当天不算逾期。</div></div>';
  }

  function syncDueQuickState(inputId) {
    var input = document.getElementById(inputId);
    if (!input) return;
    var box = input.closest ? input.closest(".due-field") : null;
    if (!box) return;
    var buttons = box.querySelectorAll(".due-quick-btn");
    for (var i = 0; i < buttons.length; i++) {
      var days = parseInt(buttons[i].getAttribute("data-days"), 10);
      var active = !!input.value && input.value === quickDueDate(days);
      buttons[i].classList.toggle("active", active);
      buttons[i].setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  function setQuickDueDate(el) {
    var inputId = el.getAttribute("data-input") || "";
    var input = document.getElementById(inputId);
    if (!input) return;
    var days = parseInt(el.getAttribute("data-days"), 10);
    if (isNaN(days)) return;
    input.value = quickDueDate(days);
    syncDueQuickState(inputId);
  }

  // ---------- 目录选择：服务器（看板后端所在主机）与本机（当前前端电脑） ----------

  var LOCAL_PICKER = "http://127.0.0.1:8799";
  var dirPick = null;   // {kind, id, values}：发起选择前保存的表单，选择后原样恢复
  var dirState = null;  // 服务器目录浏览的当前状态

  function currentTaskForm() {
    if (document.getElementById("ntTitle")) {
      return {
        kind: "new",
        values: { title: val("ntTitle"), workspace: val("ntWorkspace"), goal: val("ntGoal"),
                  note: val("ntNote"), status: val("ntStatus"), priority: val("ntPriority"),
                  dueDate: val("ntDueDate") }
      };
    }
    var saveEdit = document.querySelector("#modalRoot [data-action='save-edit-task']");
    if (saveEdit) {
      return {
        kind: "edit",
        id: saveEdit.getAttribute("data-id"),
        values: { title: val("etTitle"), workspace: val("etWorkspace"), goal: val("etGoal"),
                  note: val("etNote"), status: val("etStatus"), priority: val("etPriority"),
                  dueDate: val("etDueDate") }
      };
    }
    return null;
  }

  function openTaskForm(kind, id, values, noAnim) {
    if (kind === "edit") openEditModal(id, values, noAnim);
    else openNewTask(values, noAnim);
  }

  // 本机对话框关闭后直接把结果写回输入框：不重建弹窗，避免入场动画重播造成闪烁
  function workspaceInputId() {
    if (document.getElementById("ntWorkspace")) return "ntWorkspace";
    if (document.getElementById("etWorkspace")) return "etWorkspace";
    return "";
  }

  function loadServerDir(path, noAnim) {
    var url = "/api/fs/list" + (path ? "?path=" + encodeURIComponent(path) : "");
    api(url, "GET", undefined, { "X-Board-Request": "1" })
      .then(function (data) { dirState = data; renderDirPicker(noAnim); })
      .catch(function (err) { toast(err.message, true); });
  }

  function renderDirPicker(noAnim) {
    var d = dirState || { path: "", root: "", parent: null, atRoot: true, dirs: [] };
    var rows = d.dirs.map(function (item) {
      return '<button type="button" class="dir-row" data-action="enter-dir" data-path="' + esc(item.path) + '">' +
        '<span class="dir-arrow">▸</span>' + esc(item.name) + '</button>';
    }).join("");
    if (!rows) rows = '<p class="empty-text dir-empty">（没有子目录）</p>';
    openModal(
      '<div class="modal-head"><h2>选择服务器目录</h2>' +
      '<button class="icon-btn" data-action="cancel-dir-pick">×</button></div>' +
      '<div class="modal-body">' +
      '<p class="hint">浏览看板后端所在主机（根目录 ' + esc(d.root) + '），只能选择该根目录内的路径；前后端同机或分机均适用。</p>' +
      '<p class="dir-path">' + esc(d.path || d.root) + '</p>' +
      '<div class="dir-list">' +
      (d.atRoot ? "" :
        '<button type="button" class="dir-row dir-up" data-action="enter-dir" data-path="' +
        esc(d.parent || "") + '">↑ 上级目录</button>') +
      rows + '</div></div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-action="cancel-dir-pick">取消</button>' +
      '<button class="btn btn-primary" data-action="choose-dir">选择此目录</button>' +
      '</div>', noAnim);
  }

  function browseServerDir() {
    var form = currentTaskForm();
    if (!form) return;
    dirPick = form;
    loadServerDir("");
  }

  function chooseDir() {
    if (!dirPick || !dirState) { closeModal(); return; }
    dirPick.values.workspace = dirState.path;
    var form = dirPick;
    dirPick = null;
    openTaskForm(form.kind, form.id, form.values, true);
  }

  function cancelDirPick() {
    if (!dirPick) { closeModal(); return; }
    var form = dirPick;
    dirPick = null;
    openTaskForm(form.kind, form.id, form.values, true);
  }

  function browseLocalDir() {
    var form = currentTaskForm();
    if (!form) return;
    var inputId = workspaceInputId();
    fetch(LOCAL_PICKER + "/pick", { method: "GET" })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      })
      .then(function (data) {
        var path = (data && data.path) || "";
        if (!path) { toast("已取消选择"); return; }
        var input = inputId ? document.getElementById(inputId) : null;
        if (input) { input.value = path; toast("已填入目录"); }
      })
      .catch(function () {
        toast("未检测到本机目录助手，请在前端电脑运行 tools/dir_picker.py", true);
      });
  }

  function openNewTask(prefill, noAnim) {
    var p = prefill || {};
    var options = state.statuses.map(function (s, i) {
      var picked = p.status ? p.status === s : i === 0;
      return '<option value="' + esc(s) + '"' + (picked ? " selected" : "") + '>' + esc(s) + '</option>';
    }).join("");
    openModal(
      '<div class="modal-head"><h2>新建任务</h2><button class="icon-btn" data-action="close-modal">×</button></div>' +
      '<div class="modal-body">' +
      '<label class="field"><span>标题 <em>*</em></span><input id="ntTitle" type="text" value="' + esc(p.title || "") + '" placeholder="任务标题（必填）" autocomplete="off"></label>' +
      workspaceFieldHtml("ntWorkspace", p.workspace) +
      workspaceOptionsHtml() +
      '<label class="field"><span>目标</span><textarea id="ntGoal" rows="3" placeholder="这个任务要达成什么？">' + esc(p.goal || "") + '</textarea></label>' +
      '<label class="field"><span>备注</span><textarea id="ntNote" rows="3" placeholder="补充说明（可选）">' + esc(p.note || "") + '</textarea></label>' +
      '<label class="field"><span>状态</span><select id="ntStatus">' + options + '</select></label>' +
      '<label class="field"><span>优先级</span><select id="ntPriority">' + priorityOptionsHtml(p.priority) + '</select></label>' +
      dueDateFieldHtml("ntDueDate", p.dueDate) +
      '</div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-action="close-modal">取消</button>' +
      '<button class="btn btn-primary" data-action="save-new-task">创建任务</button>' +
      '</div>', noAnim);
    var titleInput = document.getElementById("ntTitle");
    if (titleInput) titleInput.focus();
  }

  function saveNewTask() {
    var title = val("ntTitle").trim();
    if (!title) { toast("标题不能为空", true); return; }
    var dueDate = val("ntDueDate");
    if (dueDate && dueDate < todayDateStr()) { toast("截止日期不能早于今天", true); return; }
    api("/api/tasks", "POST", {
      title: title,
      workspace: val("ntWorkspace"),
      goal: val("ntGoal"),
      note: val("ntNote"),
      status: val("ntStatus"),
      priority: val("ntPriority"),
      dueDate: dueDate
    }).then(function () {
      closeModal();
      toast("任务已创建");
      return refresh();
    }).catch(function (err) { toast(err.message, true); });
  }

  var editOriginal = null;
  function openEditModal(id, prefill, noAnim) {
    var task = taskById(id);
    if (!task) return;
    if (task.archived) { toast("请先恢复归档任务", true); return; }
    editOriginal = Object.assign({}, task);
    var p = prefill || {};
    var title = p.title !== undefined ? p.title : task.title;
    var workspace = p.workspace !== undefined ? p.workspace : (task.workspace || "");
    var goal = p.goal !== undefined ? p.goal : (task.goal || "");
    var note = p.note !== undefined ? p.note : (task.note || "");
    var status = p.status !== undefined ? p.status : task.status;
    var priority = p.priority !== undefined ? p.priority : task.priority;
    var dueDate = p.dueDate !== undefined ? p.dueDate : (task.dueDate || "");
    var options = state.statuses.map(function (s) {
      return '<option value="' + esc(s) + '"' + (s === status ? " selected" : "") + '>' + esc(s) + '</option>';
    });
    if (state.statuses.indexOf(status) < 0) {
      options.push('<option selected value="' + esc(status) + '">' + esc(status) + '</option>');
    }
    openModal(
      '<div class="modal-head"><h2>编辑任务</h2><button class="icon-btn" data-action="close-modal">×</button></div>' +
      '<div class="modal-body">' +
      '<label class="field"><span>标题 <em>*</em></span><input id="etTitle" type="text" value="' + esc(title) + '" autocomplete="off"></label>' +
      workspaceFieldHtml("etWorkspace", workspace) +
      workspaceOptionsHtml() +
      '<label class="field"><span>目标</span><textarea id="etGoal" rows="3">' + esc(goal) + '</textarea></label>' +
      '<label class="field"><span>备注</span><textarea id="etNote" rows="3">' + esc(note) + '</textarea></label>' +
      '<label class="field"><span>状态</span><select id="etStatus">' + options.join("") + '</select></label>' +
      '<label class="field"><span>优先级</span><select id="etPriority">' + priorityOptionsHtml(priority) + '</select></label>' +
      dueDateFieldHtml("etDueDate", dueDate) +
      '</div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-action="close-modal">取消</button>' +
      '<button class="btn btn-primary" data-action="save-edit-task" data-id="' + esc(id) + '">保存修改</button>' +
      '</div>', noAnim);
    var titleInput = document.getElementById("etTitle");
    if (titleInput) titleInput.focus();
  }

  function saveEditTask(id) {
    var title = val("etTitle").trim();
    if (!title) { toast("标题不能为空", true); return; }
    var task = taskById(id);
    var originalDueDate = editOriginal.dueDate || "";
    var dueDate = val("etDueDate");
    if (dueDate && dueDate !== originalDueDate && dueDate < todayDateStr()) {
      toast("截止日期不能早于今天", true);
      return;
    }
    var values = {title: title, workspace: val("etWorkspace"), goal: val("etGoal"),
      note: val("etNote"), status: val("etStatus"), priority: val("etPriority"), dueDate: dueDate};
    var changes = {};
    Object.keys(values).forEach(function (key) {
      if (values[key] !== (editOriginal[key] || "")) changes[key] = values[key];
    });
    if (!Object.keys(changes).length) { closeModal(); toast("没有检测到修改"); return; }
    api("/api/tasks/" + encodeURIComponent(id), "PATCH", changes).then(function (result) {
      toast(result.changed ? "修改已保存" : "没有检测到修改");
      return refresh().then(function () { renderDetailModal(id); });
    }).catch(function (err) { toast(err.message, true); });
  }

  function openTaskDetail(id) {
    var task = taskById(id);
    if (!task) { toast("任务不存在（可能已被删除）", true); return; }
    renderDetailModal(id);
    api("/api/tasks/" + encodeURIComponent(id) + "/view", "POST")
      .then(function () { return refresh(); })
      .catch(function (err) { toast(err.message, true); });
  }

  function renderDetailModal(id) {
    var task = taskById(id);
    if (!task) { closeModal(); return; }
    var statusIndex = state.statuses.indexOf(task.status);
    var taskLogs = state.logs.filter(function (l) { return l.taskId === id; }).slice(0, 30);
    var logsHtml = taskLogs.length
      ? taskLogs.map(function (l) {
          var meta = LOG_TYPE_META[l.type] || { label: l.type, cls: "" };
          var summary;
          if (l.type === "progress") {
            summary = "进展：" + ((l.snapshot || {}).text || "");
          } else if (l.type === "update") {
            summary = "修改：" + (l.changes || []).map(function (c) {
              return FIELD_LABEL[c.field] || c.field;
            }).join("、");
          } else {
            summary = meta.label;
          }
          return '<div class="mini-log"><span class="log-type ' + meta.cls + '">' + esc(meta.label) + '</span>' +
            '<span class="mini-log-time">' + esc(fmtFull(l.at)) + '</span>' +
            '<span class="mini-log-text">' + esc(summary) + '</span></div>';
        }).join("")
      : '<div class="hint">暂无日志</div>';

    var archiveButton = task.archived
      ? '<button class="btn" data-action="restore-task" data-id="' + esc(id) + '">恢复</button>'
      : '<button class="btn" data-action="archive-task" data-id="' + esc(id) + '">归档</button>';

    var statusDesc = (state.statusDescriptions[task.status] || "").trim();
    // 详情只展示优先级，修改需进入编辑页
    var pColor = task.priority ? priorityColor(task.priority, state.priorities.indexOf(task.priority)) : "";
    var priorityHtml = '<section class="detail-section detail-priority"><h4>优先级</h4>' +
      (task.priority
        ? '<span class="priority-pill" style="color:' + esc(pColor) + ';background:' + esc(pColor) + '14">' +
          esc(task.priority) + '</span>'
        : '<p><span class="empty-text">未设置</span></p>') +
      '</section>';
    var today = todayDateStr();
    var dueDate = task.dueDate || "";
    var dueOverdue = isTaskOverdue(task);
    var dueCompleted = task.status === COMPLETED_STATUS;
    var dueHtml = '<section class="detail-section detail-due"><h4>截止日期</h4><p>' +
      (dueDate
        ? '<span class="due-value' + (dueOverdue ? " is-overdue" : "") + '">' + esc(dueDate) + '</span>' +
          (dueOverdue ? '<span class="overdue-tag">已逾期</span>'
            : (!dueCompleted && dueDate === today ? '<span class="due-today-tag">今天截止</span>' : ""))
        : '<span class="empty-text">未设置</span>') +
      '</p></section>';
    openModal(
      '<div class="modal-head"><h2>任务详情</h2><div class="copy-feedback" role="status"></div><button class="icon-btn" data-action="close-modal">×</button></div>' +
      '<div class="modal-body">' +
      '<div class="detail-heading">' +
      '<h3 class="detail-title"><button type="button" data-action="copy-title" title="点击复制标题">' + esc(task.title) + '</button></h3>' +
      '<button type="button" class="detail-id" data-action="copy-id" title="点击复制任务 ID">' + esc(task.id) + '</button>' +
      '</div>' +
      '<div class="detail-status"><span class="dot" style="background:' + statusColor(task.status, statusIndex) + '"></span>' +
      '<span style="color:' + statusColor(task.status, statusIndex) + ';font-weight:600">' + esc(task.status) + '</span>' +
      (statusDesc ? '<span class="status-desc-hint" title="' + esc(statusDesc) + '">' + esc(oneLine(statusDesc)) + '</span>' : "") +
      (task.archived ? '<span class="archived-tag">已归档</span>' : "") + '</div>' +
      priorityHtml +
      dueHtml +
      '<section class="detail-section"><h4>项目/工作区</h4><p>' +
      (task.workspace ? nl2br(task.workspace) : '<span class="empty-text">未填写</span>') + '</p></section>' +
      '<section class="detail-section"><h4>目标</h4><p>' +
      (task.goal ? nl2br(task.goal) : '<span class="empty-text">未填写</span>') + '</p></section>' +
      '<section class="detail-section"><h4>备注</h4><p>' +
      (task.note ? nl2br(task.note) : '<span class="empty-text">未填写</span>') + '</p></section>' +
      '<section class="detail-section detail-meta">' +
      '<span>创建于 ' + esc(fmtFull(task.createdAt)) + '</span>' +
      '<span>最后修改 ' + esc(fmtFull(task.updatedAt)) + '</span>' +
      (task.archived && task.archivedAt ? '<span>归档于 ' + esc(fmtFull(task.archivedAt)) + '</span>' : "") +
      '</section>' +
      '<section class="detail-section"><h4>该任务日志（最近 30 条）</h4>' + logsHtml + '</section>' +
      '</div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-action="duplicate-task" data-id="' + esc(id) + '">复制任务</button>' +
      '<button class="btn" data-action="close-modal">关闭</button>' +
      archiveButton +
      (task.archived ? "" : '<button class="btn btn-danger-ghost" data-action="delete-task" data-id="' + esc(id) + '">删除</button>' +
      '<button class="btn btn-primary" data-action="edit-task" data-id="' + esc(id) + '">编辑</button>') +
      '</div>');
  }

  async function copyDetailText(text, label) {
    var feedback = document.querySelector(".copy-feedback");
    try {
      await navigator.clipboard.writeText(text);
    } catch (err) {
      // 局域网 HTTP 页面可能无法使用 Clipboard API。
      var input = document.createElement("textarea");
      input.value = text;
      input.style.cssText = "position:fixed;left:-9999px";
      var previous = document.activeElement;
      document.body.appendChild(input);
      try {
        input.select();
        if (!document.execCommand("copy")) throw new Error();
      } catch (error) {
        toast("复制失败，请检查剪贴板权限", true);
        return;
      } finally {
        input.remove();
        if (previous) previous.focus();
      }
    }
    if (feedback) feedback.replaceChildren();
    toast(label + "已复制", false, feedback);
  }

  function duplicateTask(id) {
    var task = taskById(id);
    if (!task) { toast("任务不存在（可能已被删除）", true); return; }
    api("/api/tasks/" + encodeURIComponent(id) + "/duplicate", "POST").then(function (result) {
      var created = result && result.task;
      closeModal();
      if (!created || !created.id) { toast("复制任务失败", true); return; }
      return refresh().then(function () {
        if (!taskById(created.id)) return;
        openEditModal(created.id);
        toast("任务已复制");
      });
    }).catch(function (err) { toast(err.message, true); });
  }

  function openDeleteConfirm(id) {
    var task = taskById(id);
    if (!task) return;
    var archiveButton = task.archived ? "" :
      '<button class="btn" data-action="archive-instead" data-id="' + esc(id) + '">改为归档（推荐）</button>';
    openModal(
      '<div class="modal-head"><h2>删除任务</h2><button class="icon-btn" data-action="close-modal">×</button></div>' +
      '<div class="modal-body">' +
      '<p class="confirm-text">确定要删除任务「<b>' + esc(task.title) + '</b>」吗？</p>' +
      '<p class="warn-text">删除后无法恢复。建议改用“归档”：归档的任务可以随时查看和恢复。</p>' +
      '</div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-action="close-modal">取消</button>' + archiveButton +
      '<button class="btn btn-danger" data-action="confirm-delete-task" data-id="' + esc(id) + '">确认删除</button>' +
      '</div>');
  }

  function archiveTask(id) {
    api("/api/tasks/" + encodeURIComponent(id) + "/archive", "POST").then(function () {
      closeModal();
      toast("任务已归档");
      return refresh();
    }).catch(function (err) { toast(err.message, true); });
  }

  function restoreTask(id) {
    api("/api/tasks/" + encodeURIComponent(id) + "/restore", "POST").then(function () {
      closeModal();
      toast("任务已恢复");
      return refresh();
    }).catch(function (err) { toast(err.message, true); });
  }

  function deleteTask(id) {
    api("/api/tasks/" + encodeURIComponent(id), "DELETE").then(function () {
      closeModal();
      toast("任务已删除");
      return refresh();
    }).catch(function (err) { toast(err.message, true); });
  }

  // ---------- 状态管理（草稿式批量保存） ----------

  // 弹窗内所有修改先记入草稿，点击「完成」时一次性保存；中途关闭会提示是否保存
  var statusDraft = [];    // [{orig, name, desc, descOrig, color, colorOrig}]，orig 为打开时的名称（新增行为 ""）
  var statusDeleted = {};  // 待删除的状态名 -> true（保存时才真正删除）
  var statusOrigDesc = {}; // 打开弹窗时的说明快照（状态名 -> 说明），用于判断说明是否被修改
  var statusOrigColor = {}; // 打开弹窗时的主题色快照（状态名 -> 颜色）
  var statusDirty = false; // 是否有未保存的修改
  var colorPicker = null;  // 当前展开调色盘的目标：{kind:"status"|"priority", index}

  // 优先级选项草稿（与状态在同一弹窗内编辑，点「完成」统一保存）
  var priorityDraft = [];
  var priorityDeleted = {};
  var priorityOrigColor = {};
  var priorityDirty = false;

  // 调色盘预设色（与看板默认状态色一致）
  var COLOR_PRESETS = STATUS_COLORS.slice();

  // ---------- 调色盘（状态 / 优先级共用） ----------

  function presetColor(index) {
    return COLOR_PRESETS[index % COLOR_PRESETS.length];
  }

  function colorChipHtml(kind, index, color) {
    var shown = color || presetColor(index);
    var open = colorPicker && colorPicker.kind === kind && colorPicker.index === index;
    return '<div class="color-wrap">' +
      '<button type="button" class="color-chip' + (open ? " open" : "") + '" data-action="toggle-color"' +
      ' data-target="' + kind + '" data-index="' + index + '" style="background:' + esc(shown) + '" title="主题色"></button>' +
      (open ? colorPaletteHtml(kind, index, color) : "") +
      '</div>';
  }

  function colorPaletteHtml(kind, index, color) {
    var current = (color || "").toLowerCase();
    var swatches = COLOR_PRESETS.map(function (c) {
      return '<button type="button" class="color-swatch' + (current === c.toLowerCase() ? " active" : "") + '"' +
        ' data-action="pick-color" data-target="' + kind + '" data-index="' + index + '" data-color="' + c + '"' +
        ' style="background:' + c + '" title="' + c + '"></button>';
    }).join("");
    return '<div class="color-pop">' + swatches +
      '<label class="color-custom">自定义' +
      '<input type="color" class="color-input" data-target="' + kind + '" data-index="' + index + '"' +
      ' value="' + esc(color || presetColor(index)) + '"></label>' +
      '<button type="button" class="color-reset" data-action="pick-color" data-target="' + kind +
      '" data-index="' + index + '" data-color="">恢复默认</button>' +
      '</div>';
  }

  // 调色盘只做局部 DOM 更新：整块重绘会让弹窗重播出场动画，表现为闪一下
  function closeColorPopover() {
    var pop = document.querySelector("#modalRoot .color-pop");
    if (pop) pop.parentNode.removeChild(pop);
    var openChip = document.querySelector("#modalRoot .color-chip.open");
    if (openChip) openChip.classList.remove("open");
    colorPicker = null;
  }

  function toggleColorPicker(kind, index) {
    var same = colorPicker && colorPicker.kind === kind && colorPicker.index === index;
    closeColorPopover();
    if (same) return;
    var chip = document.querySelector('#modalRoot .color-chip[data-target="' + kind +
      '"][data-index="' + index + '"]');
    if (!chip) return;
    var row = chip.closest("[data-color]");
    var color = row ? (row.getAttribute("data-color") || "") : "";
    chip.parentNode.insertAdjacentHTML("beforeend", colorPaletteHtml(kind, index, color));
    chip.classList.add("open");
    colorPicker = { kind: kind, index: index };
  }

  function pickColor(kind, index, color) {
    var chip = document.querySelector('#modalRoot .color-chip[data-target="' + kind +
      '"][data-index="' + index + '"]');
    if (!chip) return;
    var row = chip.closest("[data-color]");
    if (!row) return;
    // data-color 是后续 syncDraftsFromDom 的取值源，先写回再更新外观
    row.setAttribute("data-color", color || "");
    chip.style.background = color || presetColor(index);
    var nameInput = row.querySelector(kind === "priority" ? ".priority-name-input" : ".status-name-input");
    if (nameInput) nameInput.style.color = color || colorFor(index);
    if (kind === "priority") priorityDirty = true; else statusDirty = true;
    closeColorPopover();
  }

  function managerDirty() {
    return statusDirty || priorityDirty;
  }

  function statusManagerRowsHtml() {
    return statusDraft.map(function (item, index) {
      var used = state.tasks.filter(function (t) { return t.status === item.name; }).length;
      var locked = isProtectedStatus(item.orig);
      return '<div class="status-row status-row-full" data-orig="' + esc(item.orig) + '" data-color="' + esc(item.color) + '">' +
        '<div class="status-row-top">' +
        '<input type="text" class="status-name-input" value="' + esc(item.name) + '" autocomplete="off" style="color:' + esc(item.color || colorFor(index)) + '"' +
        (locked ? ' readonly title="核心状态不可重命名"' : '') + '>' +
        colorChipHtml("status", index, item.color) +
        '<span class="usage">' + used + ' 个任务</span>' +
        (locked
          ? '<span class="core-status-tag" title="核心状态不可删除">核心状态</span>'
          : '<button class="btn btn-sm btn-danger-ghost" data-action="delete-status" data-name="' + esc(item.name) + '">删除</button>') +
        '</div>' +
        '<textarea class="status-desc-input" rows="2" placeholder="状态说明">' + esc(item.desc) + '</textarea>' +
        '</div>';
    }).join("");
  }

  function renderStatusManager() {
    openModal(
      '<div class="modal-head"><h2>状态管理</h2><button class="icon-btn" data-action="close-status-mgmt">×</button></div>' +
      '<div class="modal-body">' +
      '<p class="hint">「待处理 / 进行中 / 已完成」是核心状态，名称不可编辑且不可删除；其他状态可自由新增、重命名、删除。所有状态都可填写简短说明、选择主题色（右侧调色盘，作用于状态名文字与圆点；选「恢复默认」则跟随默认配色）。所有修改在点击「完成」后统一保存；删除操作也需保存后生效。</p>' +
      '<div class="status-rows">' + statusManagerRowsHtml() + '</div>' +
      '<div class="status-add"><input id="newStatusName" type="text" placeholder="新状态名称，回车或点击添加" autocomplete="off">' +
      '<button class="btn" data-action="add-status">添加</button></div>' +
      '<h4 class="manager-subtitle">优先级选项</h4>' +
      '<p class="hint">优先级用于在任务详情中选择（下拉单选），可任意命名并配置主题色；留空表示不设置。</p>' +
      '<div class="priority-rows">' + priorityManagerRowsHtml() + '</div>' +
      '<div class="status-add"><input id="newPriorityName" type="text" placeholder="新优先级名称，回车或点击添加" autocomplete="off">' +
      '<button class="btn" data-action="add-priority">添加</button></div>' +
      '</div>' +
      '<div class="modal-foot"><button class="btn btn-primary" data-action="finish-status-mgmt">完成</button></div>');
  }

  function openStatusManager() {
    statusDraft = state.statuses.map(function (name) {
      var desc = state.statusDescriptions[name] || "";
      var color = state.statusColors[name] || "";
      return { orig: name, name: name, desc: desc, descOrig: desc, color: color, colorOrig: color };
    });
    statusDeleted = {};
    statusOrigDesc = {};
    statusOrigColor = {};
    colorPicker = null;
    state.statuses.forEach(function (name) {
      statusOrigDesc[name] = state.statusDescriptions[name] || "";
      statusOrigColor[name] = state.statusColors[name] || "";
    });
    priorityDraft = state.priorities.map(function (name) {
      var color = state.priorityColors[name] || "";
      return { orig: name, name: name, color: color, colorOrig: color };
    });
    priorityDeleted = {};
    priorityOrigColor = {};
    state.priorities.forEach(function (name) {
      priorityOrigColor[name] = state.priorityColors[name] || "";
    });
    priorityDirty = false;
    statusDirty = false;
    renderStatusManager();
  }

  // 把弹窗中当前输入同步回草稿（用于添加/删除行前保存未同步的编辑）。
  // 注意：当弹窗是确认框等没有状态行的对话框时应跳过，否则会把草稿清空。
  function syncStatusDraftFromDom() {
    var modal = document.querySelector("#modalRoot .modal");
    if (!modal) return;
    var rows = modal.querySelectorAll(".status-rows .status-row-full");
    if (!rows.length) return;
    statusDraft = [];
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var orig = row.getAttribute("data-orig") || "";
      var nameInput = row.querySelector(".status-name-input");
      var descInput = row.querySelector(".status-desc-input");
      var name = nameInput ? nameInput.value.trim() : "";
      if (!name) name = orig; // 名称被清空时保留原名，保存时校验
      statusDraft.push({
        orig: orig, name: name,
        desc: descInput ? descInput.value.trim() : "",
        descOrig: statusOrigDesc[orig] || "",
        color: row.getAttribute("data-color") || "",
        colorOrig: statusOrigColor[orig] || "",
      });
    }
  }

  function markStatusDirty() {
    statusDirty = true;
  }

  // ---------- 优先级选项（状态管理弹窗下半部分） ----------

  function priorityManagerRowsHtml() {
    return priorityDraft.map(function (item, index) {
      var used = state.tasks.filter(function (t) { return t.priority === item.name; }).length;
      return '<div class="status-row status-row-full priority-row" data-orig="' + esc(item.orig) +
        '" data-color="' + esc(item.color) + '">' +
        '<div class="status-row-top">' +
        '<input type="text" class="priority-name-input" value="' + esc(item.name) +
        '" autocomplete="off" style="color:' + esc(item.color || colorFor(index)) + '">' +
        colorChipHtml("priority", index, item.color) +
        '<span class="usage">' + used + ' 个任务</span>' +
        '<button class="btn btn-sm btn-danger-ghost" data-action="delete-priority" data-name="' + esc(item.name) + '">删除</button>' +
        '</div></div>';
    }).join("");
  }

  function syncPriorityDraftFromDom() {
    var modal = document.querySelector("#modalRoot .modal");
    if (!modal) return;
    var rows = modal.querySelectorAll(".priority-rows .priority-row");
    if (!rows.length) return;
    var draft = [];
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var orig = row.getAttribute("data-orig") || "";
      var input = row.querySelector(".priority-name-input");
      var name = input ? input.value.trim() : "";
      if (!name) name = orig; // 名称被清空时保留原名，保存时校验
      draft.push({
        orig: orig, name: name,
        color: row.getAttribute("data-color") || "",
        colorOrig: priorityOrigColor[orig] || "",
      });
    }
    priorityDraft = draft;
  }

  function syncDraftsFromDom() {
    syncStatusDraftFromDom();
    syncPriorityDraftFromDom();
  }

  function addPriorityRow() {
    var name = val("newPriorityName").trim();
    if (!name) {
      toast("请输入优先级名称", true);
      var input = document.getElementById("newPriorityName");
      if (input) input.focus();
      return;
    }
    syncDraftsFromDom();
    // 「待删除」的选项尚未真正保存删除，重新添加视为撤销删除并恢复原颜色
    if (name in priorityDeleted) {
      delete priorityDeleted[name];
      var color = priorityOrigColor[name] || "";
      priorityDraft.push({ orig: name, name: name, color: color, colorOrig: color });
      priorityDirty = true;
      renderStatusManager();
      toast("已恢复优先级「" + name + "」");
      return;
    }
    var exists = priorityDraft.some(function (item) { return item.name === name; }) ||
      state.priorities.indexOf(name) >= 0;
    if (exists) { toast("优先级名称已存在", true); return; }
    priorityDraft.push({ orig: "", name: name, color: "", colorOrig: "" });
    priorityDirty = true;
    renderStatusManager();
  }

  function deletePriorityRow(name) {
    syncDraftsFromDom();
    var item = priorityDraft.filter(function (it) { return it.name === name; })[0];
    if (!item) return;
    if (!item.orig) {
      priorityDraft = priorityDraft.filter(function (it) { return !(it.orig === "" && it.name === name); });
      priorityDirty = true;
      renderStatusManager();
      toast("已移除未保存的优先级");
      return;
    }
    var used = state.tasks.filter(function (t) { return t.priority === name; }).length;
    if (used) {
      toast("该优先级仍被 " + used + " 个任务使用，请先修改这些任务的优先级", true);
      return;
    }
    priorityDraft = priorityDraft.filter(function (it) { return it.name !== name; });
    priorityDeleted[name] = true;
    priorityDirty = true;
    renderStatusManager();
    toast("已标记删除，点击「完成」保存后生效");
  }

  function validatePriorityDraft() {
    var names = {};
    for (var i = 0; i < priorityDraft.length; i++) {
      var name = priorityDraft[i].name;
      if (!name) { toast("优先级名称不能为空", true); return false; }
      if (names[name]) { toast("优先级名称重复：「" + name + "」", true); return false; }
      names[name] = true;
    }
    return true;
  }

  function addStatusRow() {
    var name = val("newStatusName").trim();
    if (!name) {
      toast("请输入状态名称", true);
      var input = document.getElementById("newStatusName");
      if (input) input.focus();
      return;
    }
    syncStatusDraftFromDom();
    // 「待删除」的状态尚未真正保存删除，重新添加视为撤销删除并恢复原说明
    if (name in statusDeleted) {
      delete statusDeleted[name];
      var desc = statusOrigDesc[name] || "";
      var color = statusOrigColor[name] || "";
      statusDraft.push({ orig: name, name: name, desc: desc, descOrig: desc, color: color, colorOrig: color });
      statusDirty = true;
      renderStatusManager();
      toast("已恢复状态「" + name + "」");
      return;
    }
    var exists = statusDraft.some(function (item) { return item.name === name; }) ||
      state.statuses.indexOf(name) >= 0;
    if (exists) { toast("状态名称已存在", true); return; }
    statusDraft.push({ orig: "", name: name, desc: "", descOrig: "", color: "", colorOrig: "" });
    statusDirty = true;
    renderStatusManager();
  }

  function openDeleteStatusConfirm(name) {
    if (isProtectedStatus(name)) { toast("核心状态不可删除", true); return; }
    // 此时弹窗仍是状态管理列表，先把未同步的编辑写回草稿，再打开确认框
    syncStatusDraftFromDom();
    var item = statusDraft.filter(function (it) { return it.name === name; })[0];
    if (!item) return;
    if (!item.orig) {
      // 尚未保存的新增状态：直接从草稿移除即可
      syncStatusDraftFromDom();
      statusDraft = statusDraft.filter(function (it) { return !(it.orig === "" && it.name === name); });
      statusDirty = true;
      renderStatusManager();
      toast("已移除未保存的状态");
      return;
    }
    var used = state.tasks.filter(function (t) { return t.status === name; }).length;
    var warn = used
      ? "该状态仍被 <b>" + used + "</b> 个任务使用，需先修改这些任务的状态才能删除。"
      : "删除后无法恢复（保存后生效）。";
    openModal(
      '<div class="modal-head"><h2>删除状态</h2><button class="icon-btn" data-action="back-to-status-mgmt">×</button></div>' +
      '<div class="modal-body">' +
      '<p class="confirm-text">确定要删除状态「<b>' + esc(name) + '</b>」吗？</p>' +
      '<p class="warn-text">' + warn + '</p>' +
      '</div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-action="back-to-status-mgmt">取消</button>' +
      '<button class="btn btn-danger" data-action="confirm-delete-status-row" data-name="' + esc(name) + '">确认删除</button>' +
      '</div>');
  }

  function confirmDeleteStatusRow(name) {
    if (isProtectedStatus(name)) { toast("核心状态不可删除", true); return; }
    syncStatusDraftFromDom();
    statusDraft = statusDraft.filter(function (item) { return item.name !== name; });
    statusDeleted[name] = true;
    statusDirty = true;
    renderStatusManager();
    toast("已标记删除，点击「完成」保存后生效");
  }

  function validateStatusDraft() {
    var names = {};
    for (var i = 0; i < statusDraft.length; i++) {
      var name = statusDraft[i].name;
      if (!name) { toast("状态名称不能为空", true); return false; }
      if (isProtectedStatus(statusDraft[i].orig) && name !== statusDraft[i].orig) {
        toast("核心状态不可重命名", true);
        return false;
      }
      if (names[name]) { toast("状态名称重复：「" + name + "」", true); return false; }
      names[name] = true;
    }
    for (var deleted in statusDeleted) {
      if (statusDeleted[deleted] && isProtectedStatus(deleted)) {
        toast("核心状态不可删除", true);
        return false;
      }
    }
    return true;
  }

  function applyStatusDraft() {
    // 收集配置变更，由服务端统一校验并保存。
    syncDraftsFromDom();
    if (!validateStatusDraft() || !validatePriorityDraft()) return Promise.reject(new Error("__invalid__"));
    var operations = [];
    Object.keys(statusDeleted).forEach(function (name) {
      operations.push({ path: "/api/statuses/delete", body: { name: name } });
    });
    statusDraft.forEach(function (item) {
      if (!item.orig) {
        operations.push({ path: "/api/statuses", body: { name: item.name } });
      } else if (item.name !== item.orig) {
        operations.push({ path: "/api/statuses/rename", body: { from: item.orig, to: item.name } });
      }
      if (item.desc !== item.descOrig) {
        operations.push({ path: "/api/statuses/description", body: { name: item.name, description: item.desc } });
      }
      if ((item.color || "") !== (item.colorOrig || "")) {
        operations.push({ path: "/api/statuses/color", body: { name: item.name, color: item.color || "" } });
      }
    });
    Object.keys(priorityDeleted).forEach(function (name) {
      operations.push({ path: "/api/priorities/delete", body: { name: name } });
    });
    priorityDraft.forEach(function (item) {
      if (!item.orig) {
        operations.push({ path: "/api/priorities", body: { name: item.name } });
      } else if (item.name !== item.orig) {
        operations.push({ path: "/api/priorities/rename", body: { from: item.orig, to: item.name } });
      }
      if ((item.color || "") !== (item.colorOrig || "")) {
        operations.push({ path: "/api/priorities/color", body: { name: item.name, color: item.color || "" } });
      }
    });
    return api("/api/config/batch", "POST", { operations: operations });
  }

  function finishStatusMgmt() {
    if (!managerDirty()) { closeModal(); return; }
    applyStatusDraft().then(function () {
      statusDirty = false;
      priorityDirty = false;
      closeModal();
      toast("状态修改已保存");
      return refresh();
    }).catch(function (err) {
      if (err && err.message !== "__invalid__") toast(err.message, true);
    });
  }

  function closeStatusMgmt() {
    if (!managerDirty()) { closeModal(); return; }
    openModal(
      '<div class="modal-head"><h2>未保存的修改</h2><button class="icon-btn" data-action="close-status-mgmt">×</button></div>' +
      '<div class="modal-body">' +
      '<p class="confirm-text">状态管理中有未保存的修改，是否保存？</p>' +
      '<p class="warn-text">放弃修改将撤销本次所有的增删改操作。</p>' +
      '</div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-action="discard-status-mgmt">放弃修改</button>' +
      '<button class="btn btn-primary" data-action="save-close-status-mgmt">保存并关闭</button>' +
      '</div>');
  }

  function discardStatusMgmt() {
    statusDirty = false;
    priorityDirty = false;
    closeModal();
  }

  function saveCloseStatusMgmt() {
    applyStatusDraft().then(function () {
      statusDirty = false;
      priorityDirty = false;
      closeModal();
      toast("状态修改已保存");
      return refresh();
    }).catch(function (err) {
      if (err && err.message !== "__invalid__") toast(err.message, true);
    });
  }

  function logRangeLabel(value) {
    var label = "全部时间";
    LOG_RANGES.forEach(function (pair) { if (pair[0] === value) label = pair[1]; });
    return label;
  }

  function logFiltersActive() {
    return !allLogTypesSelected() || state.logRange !== "all" || !!state.search || !!state.logKeyword;
  }

  function describeLogFilters() {
    var parts = ["类型「" + logTypeSummary() + "」", "时间「" + logRangeLabel(state.logRange) + "」"];
    if (state.search) parts.push("任务「" + state.search + "」");
    if (state.logKeyword) parts.push("关键词「" + state.logKeyword + "」");
    return parts.join("　·　");
  }

  var cleanupIds = [];
  function openCleanupLogsConfirm() {
    var list = filteredLogs();
    cleanupIds = list.map(function (log) { return log.id; });
    if (!list.length) {
      openModal(
        '<div class="modal-head"><h2>清理日志</h2><button class="icon-btn" data-action="close-modal">×</button></div>' +
        '<div class="modal-body"><p class="confirm-text">当前列表没有可清理的日志。</p></div>' +
        '<div class="modal-foot"><button class="btn btn-primary" data-action="close-modal">关闭</button></div>');
      return;
    }
    var warn = logFiltersActive()
      ? "仅删除当前列表中的日志，其他日志不受影响；清理后无法恢复。"
      : "当前未设置筛选条件，将删除全部日志，请谨慎操作。";
    openModal(
      '<div class="modal-head"><h2>清理日志</h2><button class="icon-btn" data-action="close-modal">×</button></div>' +
      '<div class="modal-body">' +
      '<p class="confirm-text">将清理当前列表筛选出的日志 <b>' + list.length + '</b> 条，确定继续吗？</p>' +
      '<p class="filter-note">当前筛选：' + esc(describeLogFilters()) + '</p>' +
      '<p class="warn-text">' + warn + '</p>' +
      '</div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-action="close-modal">取消</button>' +
      '<button class="btn btn-danger" data-action="confirm-cleanup-logs">确认清理</button>' +
      '</div>');
  }

  function confirmCleanupLogs() {
    var ids = cleanupIds.slice();
    if (!ids.length) {
      closeModal();
      toast("没有可清理的日志");
      return;
    }
    api("/api/logs/cleanup", "POST", { ids: ids }).then(function (result) {
      closeModal();
      toast(result.removed ? ("已清理 " + result.removed + " 条日志") : "没有可清理的日志");
      return refresh();
    }).catch(function (err) { toast(err.message, true); });
  }

  function exportData() {
    openModal(
      '<div class="modal-head"><h2>导出数据</h2><button class="icon-btn" data-action="close-modal">×</button></div>' +
      '<div class="modal-body"><p class="confirm-text">请选择导出范围</p>' +
      '<p class="filter-note">当前页面：' + esc(state.view === "board" ? "看板" : state.view === "archive" ? "归档箱" : "日志") + '</p></div>' +
      '<div class="modal-foot"><button class="btn" data-action="export-all">导出所有</button>' +
      '<button class="btn btn-primary" data-action="export-filtered">导出当前筛选结果</button></div>');
  }

  function runExport(mode) {
    if (mode === "filtered" && state.view === "board" && filterKey() && !filterIds) {
      toast("筛选结果尚未加载，请稍后重试", true); return;
    }
    var body = { mode: mode };
    if (mode === "filtered") {
      if (state.view === "logs") {
        var selectedLogs = filteredLogs();
        body.logIds = selectedLogs.map(function (log) { return log.id; });
        var linkedIds = {};
        selectedLogs.forEach(function (log) { linkedIds[log.taskId] = true; });
        body.taskIds = state.tasks.filter(function (task) { return linkedIds[task.id]; })
          .map(function (task) { return task.id; });
      } else {
        body.taskIds = state.tasks.filter(function (task) {
          return !!task.archived === (state.view === "archive") && matchSearch(task) &&
            (state.view !== "board" || matchExtraFilters(task));
        }).map(function (task) { return task.id; });
        var selectedIds = {};
        body.taskIds.forEach(function (id) { selectedIds[id] = true; });
        body.logIds = state.logs.filter(function (log) { return selectedIds[log.taskId]; })
          .map(function (log) { return log.id; });
      }
    }
    openModal('<div class="modal-head"><h2>导出数据</h2></div>' +
      '<div class="modal-body"><div class="export-loading"><span class="spinner"></span>正在导出文件…</div></div>');
    api("/api/export", "POST", body).then(renderExportDone).catch(function (err) {
      closeModal();
      toast(err.message, true);
    });
  }

  function renderExportDone(result) {
    openModal(
      '<div class="modal-head"><h2>导出完成</h2><button class="icon-btn" data-action="close-modal">×</button></div>' +
      '<div class="modal-body">' +
      '<p class="confirm-text">备份文件已保存：</p>' +
      '<p class="export-path">' + esc(result.file || result.name || "") + '</p>' +
      '</div>' +
      '<div class="modal-foot">' +
      '<button class="btn" data-action="close-modal">关闭弹窗</button>' +
      '<button class="btn btn-primary" data-action="open-export-dir">打开目录</button>' +
      '</div>');
  }

  function openExportDir() {
    api("/api/export/open", "POST").catch(function (err) { toast(err.message, true); });
  }

  function switchView(view) {
    if (state.view === view) return;
    state.view = view;
    try { history.replaceState(null, "", "#" + view); } catch (e) { /* 忽略 */ }
    render();
  }

  function toggleColumn(el) {
    var col = el.closest ? el.closest(".column") : null;
    if (!col) return;
    var name = col.getAttribute("data-status") || "";
    var expanded = !col.classList.contains("expanded");
    col.classList.toggle("expanded", expanded);
    if (expanded) { state.expandedCols[name] = true; } else { delete state.expandedCols[name]; }
    el.textContent = expanded ? "收起" : "展开";
    el.setAttribute("aria-expanded", expanded ? "true" : "false");
  }

  // ---------- 事件 ----------

  var suppressTaskClick = false;
  document.addEventListener("pointerdown", function (ev) {
    suppressTaskClick = false;
    var bridge = window.pywebview && window.pywebview.api;
    if (!bridge || !bridge.drag_task || ev.pointerType !== "mouse" || ev.button !== 0) return;
    var card = ev.target.closest(".card, .archive-main");
    if (!card) return;
    var task = taskById(card.dataset.id);
    if (!task) return;
    ev.preventDefault();
    card.setPointerCapture(ev.pointerId);

    function stop(e) {
      if (e.pointerId !== ev.pointerId) return;
      card.removeEventListener("pointermove", move);
      card.removeEventListener("lostpointercapture", stop);
    }

    function move(e) {
      if (e.pointerId !== ev.pointerId || !(e.buttons & 1)) return;
      if (Math.hypot(e.clientX - ev.clientX, e.clientY - ev.clientY) < 6) return;
      stop(e);
      card.releasePointerCapture(e.pointerId);
      suppressTaskClick = true;
      bridge.drag_task(task).catch(function (err) {
        toast("拖拽保存失败：" + err.message, true);
      });
    }

    card.addEventListener("pointermove", move);
    card.addEventListener("lostpointercapture", stop);
  });

  document.addEventListener("click", function (ev) {
    if (suppressTaskClick && ev.detail) {
      suppressTaskClick = false;
      return;
    }
    var target = ev.target;

    // 点击类型下拉以外的区域时收起下拉
    var typeDropdown = document.getElementById("logTypeDropdown");
    if (typeDropdown && target && !typeDropdown.contains(target)) closeLogTypeMenu();

    // 点击调色盘以外的空白区域时收起调色盘（局部移除，不重绘弹窗）
    if (colorPicker && target && target.closest && !target.closest(".color-wrap")) {
      closeColorPopover();
    }

    var tab = target.closest ? target.closest(".tab") : null;
    if (tab) {
      switchView(tab.getAttribute("data-view"));
      return;
    }

    var el = target.closest ? target.closest("[data-action]") : null;
    if (!el) return;
    var action = el.getAttribute("data-action");
    var id = el.getAttribute("data-id") || "";

    switch (action) {
      case "new-task": openNewTask(); break;
      case "toggle-filters": state.filtersOpen = !state.filtersOpen; renderExtraFilters(); break;
      case "filter-status-all": state.filterStatuses = []; state.incomplete = false; render(); break;
      case "filter-incomplete": state.incomplete = !state.incomplete; state.filterStatuses = []; render(); break;
      case "filter-status": state.incomplete = false; toggleFilterValue(state.filterStatuses, el.getAttribute("data-value")); render(); break;
      case "filter-priority-all": state.filterPriorities = []; render(); break;
      case "filter-priority": toggleFilterValue(state.filterPriorities, el.getAttribute("data-value")); render(); break;
      case "reset-filters":
        state.dueFilter = "all"; state.filterStatuses = []; state.filterPriorities = [];
        state.incomplete = false; state.dueFrom = ""; state.dueTo = ""; render(); break;
      case "set-due-filter":
        state.dueFilter = el.getAttribute("data-due-filter") || "all";
        render();
        break;
      case "set-due-date": setQuickDueDate(el); break;
      case "toggle-topmost": toggleTopmost(); break;
      case "save-new-task": saveNewTask(); break;
      case "manage-statuses": openStatusManager(); break;
      case "export-data": exportData(); break;
      case "export-all": runExport("all"); break;
      case "export-filtered": runExport("filtered"); break;
      case "open-export-dir": openExportDir(); break;
      case "open-task": openTaskDetail(id); break;
      case "toggle-column": toggleColumn(el); break;
      case "copy-title": copyDetailText(el.textContent, "标题"); break;
      case "copy-id": copyDetailText(el.textContent, "任务 ID"); break;
      case "duplicate-task": duplicateTask(id); break;
      case "edit-task": openEditModal(id); break;
      case "save-edit-task": saveEditTask(id); break;
      case "archive-task": archiveTask(id); break;
      case "restore-task": restoreTask(id); break;
      case "delete-task": openDeleteConfirm(id); break;
      case "archive-instead": archiveTask(id); break;
      case "confirm-delete-task": deleteTask(id); break;
      case "cleanup-logs": openCleanupLogsConfirm(); break;
      case "confirm-cleanup-logs": confirmCleanupLogs(); break;
      case "toggle-log-types": toggleLogTypeMenu(); break;
      case "close-modal": closeModal(); break;
      case "add-status": addStatusRow(); break;
      case "add-priority": addPriorityRow(); break;
      case "browse-server-dir": browseServerDir(); break;
      case "browse-local-dir": browseLocalDir(); break;
      case "enter-dir": loadServerDir(el.getAttribute("data-path") || "", true); break;
      case "choose-dir": chooseDir(); break;
      case "cancel-dir-pick": cancelDirPick(); break;
      case "delete-priority": deletePriorityRow(el.getAttribute("data-name") || ""); break;
      case "toggle-color": toggleColorPicker(el.getAttribute("data-target"), parseInt(el.getAttribute("data-index"), 10)); break;
      case "pick-color": pickColor(el.getAttribute("data-target"), parseInt(el.getAttribute("data-index"), 10), el.getAttribute("data-color") || ""); break;
      case "delete-status": openDeleteStatusConfirm(el.getAttribute("data-name") || ""); break;
      case "confirm-delete-status-row": confirmDeleteStatusRow(el.getAttribute("data-name") || ""); break;
      case "back-to-status-mgmt": renderStatusManager(); break;
      case "finish-status-mgmt": finishStatusMgmt(); break;
      case "close-status-mgmt": closeStatusMgmt(); break;
      case "discard-status-mgmt": discardStatusMgmt(); break;
      case "save-close-status-mgmt": saveCloseStatusMgmt(); break;
    }
  });

  document.addEventListener("change", function (ev) {
    var box = ev.target;
    if (box && box.type === "checkbox" &&
        (box.hasAttribute("data-logtype-all") || box.hasAttribute("data-logtype"))) {
      applyLogTypeChange(box);
      return;
    }
    if (box && box.classList && box.classList.contains("color-input")) {
      pickColor(box.getAttribute("data-target"), parseInt(box.getAttribute("data-index"), 10), box.value);
      return;
    }
    if (box && box.id === "logTimeFilter") {
      state.logRange = box.value;
      updateLogsList();
    }
    if (box && (box.id === "ntDueDate" || box.id === "etDueDate")) {
      syncDueQuickState(box.id);
    }
  });

  document.addEventListener("input", function (ev) {
    var t = ev.target;
    if (t && (t.classList.contains("status-name-input") ||
              t.classList.contains("status-desc-input"))) {
      statusDirty = true;
    }
    if (t && t.classList.contains("priority-name-input")) {
      priorityDirty = true;
    }
    if (t && t.id === "logKeywordFilter") {
      state.logKeyword = t.value.trim();
      updateLogsList();
    }
    if (t && (t.id === "ntDueDate" || t.id === "etDueDate")) {
      syncDueQuickState(t.id);
    }
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && ev.target) {
      if (ev.target.id === "newStatusName") { addStatusRow(); }
      else if (ev.target.id === "newPriorityName") { addPriorityRow(); }
      else if (ev.target.id === "ntTitle") { saveNewTask(); }
    }
  });

  // ---------- 初始化 ----------

  function init() {
    lastToday = todayDateStr();
    var hash = (location.hash || "").replace("#", "");
    if (hash === "archive" || hash === "logs" || hash === "board") {
      state.view = hash;
    }
    var search = document.getElementById("searchInput");
    search.addEventListener("input", function (ev) {
      state.search = ev.target.value.trim();
      render();
    });
    refresh();
    window.addEventListener("pywebviewready", syncPinState);
    syncPinState();
    setInterval(pollTick, POLL_INTERVAL);
    // 页面重新可见时立即检查一次，避免后台挂起期间的更新被延迟到下一个周期
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) { pollTick(); syncPinState(); }
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
