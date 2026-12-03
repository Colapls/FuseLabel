/* CVAT 标注器：默认开启自动保存 + 缩短间隔（纯运行时注入，不动镜像、不重编译）
 *
 * 需求：标注时每次都要手动点「保存」很麻烦，希望自动保存。
 *
 * 机制（基于 CVAT v2.83 前端 bundle 实际行为）：
 *  - CVAT 内置了自动保存，Redux `settings.workspace` 里有两项：
 *      autoSave         布尔，默认 false（关闭）
 *      autoSaveInterval 毫秒，默认 900000（15 分钟）
 *    设置面板对应两个动作：`onSwitchAutoSave` / `onChangeAutoSaveInterval`。
 *  - 这两项通过 `localStorage.clientSettings` 持久化，结构是：
 *      { workspace: { autoSave: bool, autoSaveInterval: number, ... }, ... }
 *    前端启动时读一次（Q() 函数），之后用户改设置会写回。
 *
 * 做法：在设置项被读取**之前**把 localStorage 里的值改掉，CVAT 启动时就会
 * 采用我们设置好的 autoSave=true + 短间隔。之后用户仍可在设置面板里手动改，
 * 本脚本不覆盖用户在面板里的操作（用「仅在未显式设置过时才写」的策略）。
 *
 * 间隔选择：默认 60 秒。间隔太长则崩溃/断网丢标注的风险高，太短则频繁 PUT
 * 请求。60 秒在两者间取平衡；网络异常时 CVAT 会自动重试。
 *
 * 开关（localStorage）：
 *   fuselabelAutoSave = '0'   -> 完全关闭本脚本（不注入任何设置）
 *   fuselabelAutoSave = '1'   -> 开启（默认）
 *   fuselabelAutoSaveInterval = '<毫秒>'  -> 自定义间隔，默认 60000
 */
(function () {
    'use strict';

    var LS_KEY = 'fuselabelAutoSave';
    var LS_INTERVAL = 'fuselabelAutoSaveInterval';
    var DEFAULT_INTERVAL = 60000;     // 60 秒
    var SETTINGS_KEY = 'clientSettings';
    var MIN_INTERVAL = 15000;         // 下限 15 秒，避免打爆后端

    function enabled() {
        try {
            return localStorage.getItem(LS_KEY) !== '0';
        } catch (e) { return true; }
    }

    function interval() {
        var v = DEFAULT_INTERVAL;
        try {
            var raw = localStorage.getItem(LS_INTERVAL);
            if (raw) {
                var n = parseInt(raw, 10);
                if (!isNaN(n) && n > 0) { v = n; }
            }
        } catch (e) { /* ignore */ }
        return Math.max(MIN_INTERVAL, v);
    }

    function isAnnotatePage() {
        var p = location.pathname;
        // CVAT v2.83 真实标注页路由是 /tasks/<tid>/jobs/<jid>
        if (/\/tasks\/[^/]+\/jobs\/[^/]+\/?$/.test(p)) { return true; }
        if (/\/annotat(e|ion)\/?$/.test(p)) { return true; }
        if (document.querySelector('.cvat-canvas-container')) { return true; }
        return false;
    }

    /* 读出 clientSettings.workspace 的当前值（不存在则用默认值） */
    function readSettings() {
        var raw = null;
        try { raw = localStorage.getItem(SETTINGS_KEY); } catch (e) { /* ignore */ }
        var obj = {};
        if (raw) {
            try {
                var parsed = JSON.parse(raw);
                if (parsed && typeof parsed === 'object') { obj = parsed; }
            } catch (e) { obj = {}; }
        }
        if (!obj.workspace || typeof obj.workspace !== 'object') {
            obj.workspace = {};
        }
        return obj;
    }

    function writeSettings(obj) {
        try {
            localStorage.setItem(SETTINGS_KEY, JSON.stringify(obj));
            return true;
        } catch (e) { return false; }
    }

    /* 打补丁：autoSave=true + 短间隔。
     * 只在用户**没有**显式设置过时写入，避免覆盖用户在设置面板里的选择。
     *
     * 注意 CVAT 前端读设置时的逻辑：
     *   const p = localStorage.getItem("clientSettings");
     *   if (!p) return;          // 完全没有 clientSettings 就直接返回
     *   const h = JSON.parse(p);
     *   const f = {player: r.player, workspace: r.workspace, imageFilters: []};
     *   // 只把 h 里存在且值 !== undefined 的键覆盖到 f 上
     *   ...
     * 所以 localStorage 里必须写成 {workspace: {autoSave, autoSaveInterval}} 的结构，
     * 顶层是 workspace（不是 settings.workspace）。
     */
    function apply() {
        if (!enabled()) { return; }
        var obj = readSettings();
        var ws = obj.workspace;
        var changed = false;

        // autoSave：用户显式设成 false 才不动；undefined 说明从没设过 -> 打开
        if (ws.autoSave === undefined) {
            ws.autoSave = true;
            changed = true;
        }
        // autoSaveInterval：默认 900000（15 分钟）太长；用户设成别的值则尊重
        if (ws.autoSaveInterval === undefined || ws.autoSaveInterval === 900000) {
            ws.autoSaveInterval = interval();
            changed = true;
        }
        if (changed) {
            writeSettings(obj);
        }
    }

    /* CVAT 前端启动时读 clientSettings。必须赶在它读之前写好，
     * 所以进入标注页时立刻执行一次，并在之后持续兜底。
     * 兜底只在「值被改回默认」时纠正，用户在面板里的手动设置会被尊重。
     *
     * CVAT 是 SPA：从任务列表点进标注页不会重新加载 HTML，
     * 所以光靠一次执行不够 —— 用 history API 监听路由变化，
     * 每次进入标注页都补一次设置。
     */
    function boot() {
        if (!isAnnotatePage()) { return; }
        apply();

        setInterval(function () {
            if (!isAnnotatePage()) { return; }
            var obj = readSettings();
            var ws = obj.workspace;
            // 用户明确关掉了自动保存 -> 尊重，不改
            if (ws.autoSave === false) { return; }
            if (ws.autoSave !== true || ws.autoSaveInterval === undefined ||
                ws.autoSaveInterval === 900000) {
                apply();
            }
        }, 5000);
    }

    /* SPA 路由变化监听：进入标注页时补写设置 */
    function watchRoute() {
        var lastPath = location.pathname;
        function check() {
            if (location.pathname !== lastPath) {
                lastPath = location.pathname;
                if (isAnnotatePage()) {
                    try { apply(); } catch (e) { /* ignore */ }
                }
            }
        }
        try {
            var hist = window.history;
            if (hist && hist.pushState) {
                var origPush = hist.pushState;
                hist.pushState = function () {
                    var r = origPush.apply(this, arguments);
                    setTimeout(check, 0);
                    return r;
                };
                var origReplace = hist.replaceState;
                hist.replaceState = function () {
                    var r = origReplace.apply(this, arguments);
                    setTimeout(check, 0);
                    return r;
                };
            }
            window.addEventListener('popstate', check);
        } catch (e) { /* ignore */ }
    }

    /* 入口：只在标注页生效。
     *
     * 时序要点：CVAT 前端启动时读 clientSettings，必须赶在它读之前写好。
     * 脚本用 defer 加载，此时 document.readyState 可能是 'loading'，
     * 但 localStorage 已可用；路由判断用 pathname，不依赖 DOM，
     * 所以可以立刻写 —— 但必须先确认当前确实是标注页，
     * 否则在登录页/任务列表页也会写入设置（无谓地污染用户配置）。
     */
    function run() {
        if (!isAnnotatePage()) { return; }
        apply();
    }

    // 立刻执行一次（defer 脚本执行时 DOM 未就绪但 localStorage 已可用）
    try { run(); } catch (e) { /* ignore */ }
    try { watchRoute(); } catch (e) { /* ignore */ }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
