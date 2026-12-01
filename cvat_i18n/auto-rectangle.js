/* CVAT 标注器：默认矩形 2 Points + 连续绘制（纯运行时注入，不动镜像、不重编译）
 *
 * 需求：标注时默认就是「矩形 / By 2 points」工具；画完一个框后直接能在图上
 * 继续拖出下一个框，不用每次重新去左边工具栏点矩形。
 *
 * 机制（基于 CVAT v2.83 源码实际行为）：
 *  - CVAT 画完一个 shape 后会把 activeControl 重置为 CURSOR（工具退出绘制态），
 *    这就是「每画一个都要重新选矩形」的根因。
 *  - CVAT 自带快捷键 N = "Draw mode / Repeat the latest procedure of drawing
 *    with the same parameters"（SWITCH_DRAW_MODE_STANDARD_CONTROLS，默认 "n"），
 *    它用上一次的 label + 绘制方法（含 2 Points）重新进入绘制态。
 *  - 画布元素在画完后会派发 DOM 事件 `canvas.drawn`。
 *  => 监听 canvas.drawn，延迟派发一个 N 键，自动重开矩形绘制，实现连续画框。
 *
 * 首次进入：自动点一次矩形工具按钮，确保处于矩形绘制态（2 Points 是 CVAT
 * 默认绘制方法 GD.CLASSIC，无需额外点击）。
 *
 * 只在标注工作区生效；可用 localStorage 关掉：
 *   localStorage.setItem('skysieveAutoRectangle', '0')   // 关闭
 *   localStorage.setItem('skysieveAutoRectangle', '1')   // 开启（默认）
 */
(function () {
    'use strict';

    var LS_KEY = 'skysieveAutoRectangle';
    var DRAW_EVENT = 'canvas.drawn';

    function enabled() {
        try {
            var v = localStorage.getItem(LS_KEY);
            return v !== '0';
        } catch (e) { return true; }
    }

    function isAnnotatePage() {
        var p = location.pathname;
        // CVAT v2.83 真实标注页路由是 /tasks/<tid>/jobs/<jid>（无 /annotate 后缀），
        // 另有 frame 等查询参数。排除 analytics 详情页。
        if (/\/tasks\/[^/]+\/jobs\/[^/]+\/?$/.test(p)) { return true; }
        if (/\/annotat(e|ion)\/?$/.test(p)) { return true; }   // 兼容其它版本
        // DOM 兜底：画布容器 + 矩形工具都在，说明确实在标注工作区
        if (document.querySelector('.cvat-canvas-container') &&
            document.querySelector('.cvat-draw-rectangle-control')) { return true; }
        return false;
    }

    // 派发一次 N 键（CVAT 的 Draw mode 快捷键），触发「同参数重复绘制」
    function pressDrawMode() {
        var opts = {
            key: 'n', code: 'KeyN', keyCode: 78, which: 78,
            bubbles: true, cancelable: true, composed: true,
        };
        var target = document.activeElement;
        // 焦点在输入框里时 N 不会触发快捷键，改发给 document.body
        if ((target && /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName)) ||
            (target && target.isContentEditable)) {
            target = document.body;
        }
        try {
            target.dispatchEvent(new KeyboardEvent('keydown', opts));
            setTimeout(function () {
                try { target.dispatchEvent(new KeyboardEvent('keyup', opts)); } catch (e2) {}
            }, 20);
        } catch (e) {
            // 老浏览器不支持 KeyboardEvent 构造器的情况
            var ev = document.createEvent('Event');
            ev.initEvent('keydown', true, true);
            ev.key = 'n'; ev.keyCode = 78; ev.which = 78;
            target.dispatchEvent(ev);
        }
    }

    var drawTimer = null;
    function onDrawn() {
        if (!enabled()) { return; }
        // CVAT 在 drawn 之后同步把 activeControl 置 CURSOR；稍等一拍再重开，
        // 避免和它的状态重置竞争。合并连续事件，只重开一次。
        if (drawTimer) { clearTimeout(drawTimer); }
        drawTimer = setTimeout(function () {
            drawTimer = null;
            if (enabled() && isAnnotatePage()) { pressDrawMode(); }
        }, 60);
    }

    // 找画布元素并挂事件。CVAT 的 canvas.drawn 派发在 .cvat-canvas-container 内，
    // 事件带 bubbles 时在容器上用捕获也能收到；这里直接挂在 document 捕获阶段。
    var bound = false;
    function bind() {
        if (bound || !isAnnotatePage()) { return; }
        bound = true;
        document.addEventListener(DRAW_EVENT, onDrawn, true);
    }

    // 首次进入自动激活矩形工具：点开矩形按钮，让 CVAT 进入矩形绘制态。
    // 只做一次（懒标记），避免每次重渲染都去点、打断用户手动切换工具。
    var autoActivated = false;
    function autoActivate() {
        if (autoActivated || !enabled() || !isAnnotatePage()) { return; }
        var btn = document.querySelector('.cvat-draw-rectangle-control');
        if (!btn || btn.classList.contains('cvat-disabled-canvas-control')) { return; }
        autoActivated = true;
        try { btn.click(); } catch (e) { /* ignore */ }
        // 点击矩形按钮只打开 popover（选 label / 绘制方法），
        // 用户仍需点 popover 里的 Shape 提交一次；之后就由 N 连续绘制接管。
    }

    function tick() {
        bind();
        autoActivate();
    }

    // 用轻量轮询跟住 SPA 挂载（标注页画布是异步渲染的），1 秒后停止高频。
    var tries = 0;
    var timer = setInterval(function () {
        tick();
        tries += 1;
        if (tries > 120) { clearInterval(timer); }   // 最多跟 2 分钟
    }, 1000);
    tick();

    // 路由切换（进入标注页）时再试一次
    window.addEventListener('hashchange', tick);
    window.addEventListener('popstate', tick);
})();
