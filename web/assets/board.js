const $ = (id) => document.getElementById(id);
const esc = (x) =>
    String(x ?? "").replace(
        /[&<>"']/g,
        (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
    );
const tm = (ms) => (ms > 0 ? new Date(ms).toLocaleTimeString("zh-CN", { hour12: false }) : "—");
const clock = (ms) => (ms > 0 ? new Date(ms).toLocaleString("zh-CN", { hour12: false }) : "—");
const warn = (msg) => {
    $("error").textContent = msg || "";
    $("error").hidden = !msg;
};
let apiKey = "";
async function api(path, data, method, allowed = []) {
    const headers = { "X-API-Key": apiKey || "local" };
    const opts = {
        headers,
        method: method || (data !== undefined ? "POST" : "GET"),
        cache: "no-store",
        signal: AbortSignal.timeout(15000),
    };
    if (data instanceof FormData) opts.body = data;
    else if (data !== undefined) {
        headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(data);
    }
    const r = await fetch("/api/" + path, opts);
    if (r.status === 401 || r.status === 403) {
        if (!$("auth").open) $("auth").showModal();
        throw Error("请使用有权限的访问密钥");
    }
    if (allowed.includes(r.status)) return null;
    const text = await r.text();
    let body = null;
    try {
        body = JSON.parse(text);
    } catch {
        body = text;
    }
    if (!r.ok)
        throw Error(
            (body?.error || (typeof body?.detail === "string" ? body.detail : "请求失败")) +
                " (" +
                r.status +
                ")",
        );
    return body;
}
function action(fn) {
    return async (ev) => {
        const button = ev?.currentTarget;
        if (button?.tagName === "BUTTON") button.disabled = true;
        warn("");
        try {
            await fn(ev);
        } catch (e) {
            warn(e.message);
        } finally {
            if (button?.tagName === "BUTTON") button.disabled = false;
        }
    };
}
function authentication(fn) {
    $("login").onclick = () => {
        $("secret").value = apiKey;
        $("auth").showModal();
    };
    $("access").onsubmit = action(async (e) => {
        e.preventDefault();
        apiKey = $("secret").value.trim();
        $("secret").value = "";
        $("auth").close();
        await fn();
    });
    $("cancel").onclick = () => $("auth").close();
}

let catalog = { sources: [], catalog: [], hooks: [] },
    source = null,
    current = "changes",
    selection = null,
    byRole = "",
    changes = [],
    offset = 0,
    request = 0;
const kinds = {
    baseline: ["初始", "idle"],
    opened: ["新增", "open"],
    edited: ["修改", "edit"],
    closed: ["下架", "closed"],
    reopened: ["重开", "open"],
};
const outcomes = {
    baseline: "建立基线",
    not_modified: "内容未变",
    unchanged: "无变化",
    changed: "已更新",
    confirming: "等待确认",
    error: "检查失败",
    expired: "节点超时",
};
const stages = {
    inbox: "站内",
    pending: "待投递",
    sending: "投递中",
    sent: "已送达",
    dead: "待重试",
    cancelled: "已停发",
};
const fields = {
    title: "岗位名称",
    city: "工作地点",
    department: "业务部门",
    contract: "用工形式",
    deadline: "截止日期",
    summary: "岗位职责",
    url: "职位链接",
};
const label = (k) => `<span class="pill ${kinds[k][1]}">${kinds[k][0]}</span>`;
const plural = (e) =>
    e.fields.map((k) => fields[k]).join(" · ") ||
    { baseline: "初始记录", opened: "首次发布", closed: "连续两轮未发现", reopened: "已重新发布" }[e.kind];
const icons = [
    "M4 8h16v12H4z M9 8V5h6v3 M4 12l8 3 8-3 M12 13v4",
    "M4 17l6-6 4 4 6-9 M14 6h6v6",
    "M4 6h16v13H4z M4 7l8 7 8-7",
    "M12 7v6l3 2 M4 6l-1 4 4-1 M4 10a8 8 0 1 1 1 7",
];
const blank = (s) => `<div class="empty">${esc(s)}</div>`;
const panel = (title, body, right = "") =>
    `<section class="panel"><div class="ph between"><h2>${esc(title)}</h2>${right}</div>${body}</section>`;
const base = () => `sources/${source.id}`;
const feedback = (msg) => {
    $("feedback").hidden = !msg;
    $("feedback").textContent = msg;
};
const version = (e) => (e.version === 1 ? "v1" : `v${e.version - 1} → v${e.version}`);
function metrics() {
    $("metrics").innerHTML = [
        ["在招岗位", source.active],
        ["累计变更", source.changes],
        ["未读通知", source.unread],
        ["检查次数", source.polls],
    ]
        .map(
            ([key, value], i) =>
                `<div class="stat"><div><span>${key}</span><strong class="num">${value}</strong></div><div><svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${icons[i]}"/></svg></div></div>`,
        )
        .join("");
    $("unread").textContent = source.unread || "";
    $("mode").textContent = !source.enabled
        ? "暂停中"
        : source.manual
          ? "离线演示"
          : source.failures
            ? "退避中"
            : "监测中";
    $("last").textContent =
        `上次检查 ${clock(source.last_ms)}　${source.manual ? "手动推进" : "下次 " + clock(source.next_ms)}`;
    $("subtitle").textContent = source.manual
        ? "当前展示合成岗位。推进一轮即可查看下一次完整检查的结果。"
        : "按来源查看职位修订，跟进关注地点和岗位。";
    $("step").hidden = !source.enabled || Boolean(source.manual && !catalog.demo);
    $("step").textContent = source.manual ? "推进一轮" : "请求检查";
    $("subscribe").hidden = false;
}
function record(e) {
    if (!e) return panel("版本对照", blank("选择一个变更以查看详细内容。"));
    const info = e.after || e.before;
    const diff = e.kind === "edited" || e.fields.length;
    let content;
    if (diff) {
        content =
            `<div class="legend"><span>修改前　v${e.version - 1}</span><span>修改后　v${e.version}</span></div>` +
            Object.keys(fields)
                .filter((k) => e.fields.includes(k))
                .map(
                    (k) =>
                        `<div class="diff"><h3>${fields[k]}</h3><div class="pair edited"><div>${esc(e.before[k] || "未注明")}</div><div>${esc(e.after[k] || "未注明")}</div></div></div>`,
                )
                .join("");
    } else {
        content =
            `<div class="solo"><div class="row">${label(e.kind)}<span class="muted">${plural(e)}</span></div><dl class="kv">` +
            ["city", "department", "contract", "deadline", "summary"]
                .map((k) => `<dt>${fields[k]}</dt><dd>${esc(info[k] || "未注明")}</dd>`)
                .join("") +
            "</dl></div>";
    }
    return `<section class="panel record"><div class="ph between"><div><h2>${esc(info.title)}</h2><p class="muted">${esc(info.department)}　·　${esc(info.contract)}　·　${esc(e.reference)}</p></div><span class="rev">${version(e)}</span></div>
<div class="pad">${content}</div><div class="between end"><small>第 ${e.poll_no} 轮 · ${clock(e.occurred_ms)}</small><div class="actions">${source.manual ? "" : `<a href="${esc(info.url)}" rel="noopener noreferrer" target="_blank">岗位原文 ↗</a>`}<button class="plain" data-history="${e.role_id}">版本历史</button></div></div></section>`;
}
function changeView() {
    const e = changes.find((c) => c.id === selection) || changes[0];
    const list = changes
        .map(
            (c) =>
                `<button class="change" data-change="${c.id}" aria-pressed="${e?.id === c.id}"><span class="between">${label(c.kind)}<small class="mono">#${c.poll_no}　${tm(c.occurred_ms)}</small></span><strong>${esc((c.after || c.before).title)}</strong><small>${esc(plural(c))}</small></button>`,
        )
        .join("");
    return `<div class="columns">${panel(byRole ? "岗位版本" : "变更记录", `<div class="entries">${list || blank("建立基线后，就会在这里记录新的变更。")}</div>` + pages(changes.length === 25), byRole ? '<button data-return="all" class="plain">查看全部</button>' : `<small>${source.pending ? source.pending + " 个岗位待确认" : "按检查轮次排序"}</small>`)}${record(e)}</div>`;
}
function pages(next) {
    if (!next && offset === 0) return "";
    return `<div class="row pager"><button data-page="-1" ${offset === 0 ? "disabled" : ""}>上一页</button><span class="mono small">${1 + offset / 25}</span><button data-page="1" ${next ? "" : "disabled"}>下一页</button></div>`;
}
function rolesView(data) {
    const rows = data.items
        .map((job) => {
            const d = job.detail;
            return `<div class="item"><div><div class="actions"><span class="pill ${job.state === "closed" ? "closed" : job.misses ? "warn" : ""}">${job.state === "closed" ? "已下架" : job.misses ? "待确认" : "在招"}</span><h3>${esc(d.title)}</h3></div><small>${esc(d.city)}　·　${esc(d.department)}　·　${esc(d.contract)}　·　${esc(job.reference)}</small></div><div class="actions"><code>v${job.version}</code><button data-history="${job.id}">版本历史</button></div></div>`;
        })
        .join("");
    return panel(
        "全部岗位",
        (rows || blank("暂无有效岗位清单。")) + pages(data.offset + 25 < data.total),
        `<small>共 ${data.total} 条</small>`,
    );
}
function noticesView(rows) {
    const list = rows
        .map(
            (n) =>
                `<div class="item ${n.read_ms ? "" : "new"}"><div><div class="actions">${label(n.kind)}<h3>${esc(n.title)}</h3></div><small>${esc(n.label)}　·　${stages[n.stage]}　·　${clock(n.created_ms)}</small></div><div class="actions">${n.read_ms ? "" : `<button data-read="${n.id}">标为已读</button>`}<button data-notice="${n.event_id}" data-role="${n.role_id}">查看版本</button>${n.hook ? `<button data-delivery="${n.id}">投递记录</button>` : ""}${n.stage === "dead" ? `<button data-retry="${n.id}">重试</button>` : ""}</div></div>`,
        )
        .join("");
    return panel(
        "收件箱",
        (list || blank("没有匹配的变更。新增订阅后，从下一次有效检查开始匹配。")) + pages(rows.length === 25),
        `<small>${source.unread} 条未读</small>`,
    );
}
function rulesView(data) {
    return panel(
        "订阅规则",
        data.rules
            .map(
                (r) =>
                    `<div class="item"><div><h3>${esc(r.label)}　<span class="pill ${r.enabled ? "" : "idle"}">${r.enabled ? "启用中" : "已暂停"}</span></h3><div>${esc(r.keywords || "全部关键词")}　·　${esc(r.city || "全部地点")}${r.excludes ? "　·　排除 " + esc(r.excludes) : ""}</div><small>${r.kinds
                        .split(",")
                        .map((k) => kinds[k][0])
                        .join(
                            " / ",
                        )}　·　${esc(r.hook || "站内收件箱")}</small></div><div class="actions"><button data-rule="${r.id}" data-value="${!r.enabled}">${r.enabled ? "暂停订阅" : "启用订阅"}</button></div></div>`,
            )
            .join("") || blank("点击「新增订阅」选择关注的关键词和工作地点。"),
    );
}
function logView(data) {
    return panel(
        "检查日志",
        `<div class="scroll"><table><thead><tr><th>轮次</th><th>检查时间</th><th>结果</th><th>HTTP</th><th>岗位数</th><th>记录数</th><th>耗时</th><th>下次检查</th></tr></thead><tbody>${data.polls.map((p) => `<tr><td class="mono">#${p.seq}</td><td>${clock(p.at_ms)}</td><td><span class="pill ${p.detail ? "warn" : ""}">${esc(outcomes[p.outcome])}</span> ${esc(p.detail || "")}</td><td>${source.manual ? "—" : p.status || "—"}</td><td>${p.observed ?? "—"}</td><td>${p.emitted}</td><td>${source.manual ? "—" : p.latency_ms + " ms"}</td><td>${source.manual ? "手动" : clock(p.next_ms)}</td></tr>`).join("")}</tbody></table></div>`,
        "<small>最近 40 轮</small>",
    );
}

async function render() {
    if (!source) return;
    const stamp = ++request;
    for (const button of $("tabs").querySelectorAll("button"))
        button.setAttribute("aria-pressed", button.dataset.tab === current);
    const page = `limit=25&offset=${offset}`;
    let html;
    if (current === "changes") {
        const items = await api(
            base() + `/events?${page}` + (byRole ? "&role_id=" + encodeURIComponent(byRole) : ""),
        );
        if (stamp !== request) return;
        changes = items;
        html = changeView();
    } else if (current === "roles") {
        html = rolesView(await api(base() + "/roles?" + page));
    } else if (current === "inbox") {
        html = noticesView(await api(base() + "/inbox?" + page));
    } else {
        const data = await api(base());
        if (stamp !== request) return;
        html = current === "rules" ? rulesView(data) : logView(data);
    }
    if (stamp !== request) return;
    $("stage").innerHTML = html;
}
function reset(tab = "changes") {
    offset = 0;
    selection = null;
    byRole = "";
    current = tab;
}
async function sync(id = source?.id) {
    const stamp = ++request;
    const data = await api("overview");
    if (stamp !== request) return;
    catalog = data;
    source = data.sources.find((s) => s.id === id) || data.sources[0] || null;
    $("live").lastElementChild.textContent = data.workers.nodes ? "节点在线" : "节点离线";
    $("live").classList.toggle("off", !data.workers.nodes);
    $("welcome").hidden = !!source;
    $("work").hidden = !source;
    $("sample").hidden = $("demoHint").hidden = !data.demo;
    $("follow").hidden = !data.catalog.length && data.demo;
    if (!source) {
        $("step").hidden = $("subscribe").hidden = true;
        return;
    }
    $("source").innerHTML = data.sources
        .map((s) => `<option value="${s.id}">${esc(s.label)}</option>`)
        .join("");
    $("source").value = source.id;
    metrics();
    await render();
}
async function follow(code) {
    const data = code === "demo" ? await api("demo", {}) : await api("sources", { code });
    reset();
    await sync(data.id);
}
function manage() {
    const sources = catalog.sources
        .map(
            (s) =>
                `<div class="item"><div><h3>${esc(s.label)}</h3><small>${s.manual ? "手动演示" : "最短间隔 " + s.base_s + " 秒"}</small></div><div class="actions"><button data-enable="${s.id}" data-val="${!s.enabled}">${s.enabled ? "暂停" : "恢复"}</button></div></div>`,
        )
        .join("");
    const feeds = catalog.catalog
        .concat(catalog.demo ? [{ code: "demo", label: "示例岗位及订阅" }] : [])
        .filter((f) => !catalog.sources.some((s) => s.code === f.code));
    $("feeds").innerHTML =
        sources +
            feeds
                .map(
                    (f) =>
                        `<div class="item"><div><h3>${esc(f.label)}</h3><small>${esc(f.kind || "合成数据")}</small></div><div class="actions"><button data-follow="${esc(f.code)}">关注</button></div></div>`,
                )
                .join("") || blank("部署者尚未配置数据源。");
    $("manage").showModal();
}
$("follow").onclick = $("sources").onclick = manage;
$("feeds").onclick = action(async (e) => {
    const d = e.target.closest("button")?.dataset;
    if (!d) return;
    $("manage").close();
    if (d.follow) await follow(d.follow);
    else if (d.enable) {
        await api("sources/" + d.enable + "/enabled", { enabled: d.val === "true" });
        await sync();
    }
});
$("sample").onclick = action(() => follow("demo"));
$("refresh").onclick = action(() => {
    feedback("");
    return sync();
});
$("source").onchange = action(async () => {
    reset();
    feedback("");
    await sync($("source").value);
});
$("step").onclick = action(async () => {
    if (source.manual) {
        const v = await api(base() + "/advance", {});
        reset();
        feedback(
            v.pending
                ? `有 ${v.pending} 个岗位暂时缺失。下一轮有效清单仍未出现才会确认下架。`
                : `本轮已检查，记录 ${v.emitted} 项变更。`,
        );
    } else {
        const v = await api(base() + "/schedule", {});
        feedback("已安排检查，最早执行时间 " + clock(v.due_ms));
    }
    await sync();
});
$("tabs").onclick = action(async (e) => {
    const tab = e.target.closest("[data-tab]")?.dataset.tab;
    if (tab) {
        reset(tab);
        feedback("");
        await render();
    }
});
$("subscribe").onclick = () => {
    $("newRule").reset();
    $("hook").innerHTML =
        '<option value="">站内收件箱</option>' +
        (source.manual
            ? ""
            : catalog.hooks.map((h) => `<option value="${esc(h)}">站内 + ${esc(h)}</option>`).join(""));
    $("ruleDialog").showModal();
};
$("newRule").onsubmit = action(async (e) => {
    e.preventDefault();
    const data = new FormData(e.target);
    const kinds = data.getAll("kind");
    const fd = Object.fromEntries(data);
    delete fd.kind;
    fd.kinds = kinds;
    if (!kinds.length) {
        e.target.querySelector("input[name=kind]").focus();
        return;
    }
    $("ruleDialog").close();
    const response = await api(base() + "/rules", fd);
    reset("rules");
    feedback(response.reused ? "该条件已有订阅，已复用并启用。" : "订阅已保存，从下一轮变更开始匹配。");
    await sync();
});
function reveal() {
    if (innerWidth <= 860) document.querySelector(".record")?.scrollIntoView({ behavior: "smooth" });
}
$("stage").onclick = action(async (ev) => {
    const d = ev.target.closest("button")?.dataset;
    if (!d) return;
    if (d.change) {
        selection = d.change;
        $("stage").innerHTML = changeView();
        reveal();
        return;
    }
    if (d.history || d.notice) {
        reset();
        byRole = d.history || d.role;
        selection = d.notice || null;
        await render();
        reveal();
        return;
    }
    if (d.return) {
        reset();
        await render();
        return;
    }
    if (d.page) {
        offset = Math.max(0, offset + 25 * Number(d.page));
        selection = null;
        await render();
        return;
    }
    if (d.rule) await api(base() + "/rules/" + d.rule + "/enabled", { enabled: d.value === "true" });
    if (d.read) await api("notices/" + d.read + "/read", {});
    if (d.retry) await api("notices/" + d.retry + "/retry", {});
    if (d.delivery) {
        const rows = await api("notices/" + d.delivery + "/attempts");
        $("delivery").innerHTML =
            rows
                .map(
                    (row) =>
                        `<div class="item"><div><strong>第 ${row.cycle + 1} 轮 · 尝试 ${row.attempt}</strong><p>${clock(row.started_ms)}　${esc(row.result || "进行中")}</p></div></div>`,
                )
                .join("") || blank("尚未进行投递。");
        $("attempts").showModal();
        return;
    }
    await sync();
});
for (const button of document.querySelectorAll("[data-close]"))
    button.onclick = () => $(button.dataset.close).close();
authentication(async () => {
    request++;
    source = null;
    catalog = { catalog: [], sources: [], hooks: [] };
    changes = [];
    feedback("");
    reset();
    for (const id of ["source", "metrics", "stage", "feeds", "delivery", "hook", "unread", "last"])
        $(id).replaceChildren();
    $("newRule").reset();
    $("work").hidden = $("step").hidden = $("subscribe").hidden = true;
    await sync();
});
action(() => sync())();
setInterval(() => {
    if (!document.hidden && !document.querySelector("dialog[open]") && source && !source.manual) {
        action(() => sync())();
    }
}, 30000);
