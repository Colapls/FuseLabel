/* CVAT 页面上的「自动补全」+「FuseLabel 拆帧 / 打包工具」入口（不动镜像、不重编译）
 *
 * 位置：顶部导航栏里，「中 / EN」语言切换按钮的**左侧**，与语言切换同一行。
 * 从左到右： [自动补全] [拆帧 / 打包工具] [中/EN]。
 * 没有顶栏的页面（登录页）退回右上角，三个按钮依次向左排开。
 *
 * 点开的是本机的拆帧 / 打包网页端（Video_Frame_Extraction/webui，端口 8091）：
 *   - 「自动补全」    -> /autofill.html（CVAT 导出 -> 全量真值回填的网页版）
 *   - 「拆帧 / 打包」 -> /（原有的拆帧可视化与 CVAT 任务打包）
 * host 跟着当前页面走，所以本机 localhost 和局域网 IP 都能用。
 *
 * 锚点用 i18n-zh.js 挂的 #cvat-i18n-switch：
 *   - 它在顶栏时带 .cvat-i18n-switch-in-header，本按钮插到它前面、用行内浅色样式；
 *   - 它是右上角悬浮时，本按钮同样悬浮、定位到它左边。
 * 用 MutationObserver 跟住 SPA 重渲染（和语言切换同一套机制），被 React 冲掉会自动补回。
 *
 * 端口对不上时按钮会自己变灰并提示「没起」——用 fetch 探一下即可
 * （跨域被拒也算「没起」，不影响主流程）。
 */
(function () {
    'use strict';

    var PORT = 8091;
    var LS_KEY = 'cvatI18nLang';
    var LINK_ID = 'skysieve-tools-link';
    var FILL_ID = 'skysieve-fill-link';
    var SW_ID = 'cvat-i18n-switch';
    var HEADER_FLAG = 'cvat-i18n-switch-in-header';

    function isZh() {
        try {
            var l = localStorage.getItem(LS_KEY);
            if (l) { return l === 'zh'; }
        } catch (e) { /* ignore */ }
        return ((navigator.language || '') + (navigator.userLanguage || ''))
            .toLowerCase().indexOf('zh') === 0;
    }

    var base = location.protocol + '//' + location.hostname + ':' + PORT + '/';
    var url = base;
    var fillUrl = base + 'autofill.html';

    function makeLink(id, href, iconText, zhText, enText) {
        var zh = isZh();
        var a = document.createElement('a');
        a.id = id;
        a.href = href;
        a.target = '_blank';
        a.rel = 'noopener';
        a.title = href;
        var icon = document.createElement('span');
        icon.setAttribute('aria-hidden', 'true');
        icon.textContent = iconText;
        var label = document.createElement('span');
        label.className = 'skysieve-link-label';
        label.textContent = zh ? zhText : enText;
        a.appendChild(icon);
        a.appendChild(label);
        return a;
    }

    // 顶栏内：与语言切换一致的浅色行内按钮，不抢主导航视觉
    var HEADER_CSS = 'position:static;display:inline-flex;align-items:center;gap:5px;' +
        'font:13px/1 sans-serif;margin-right:8px;padding:6px 10px;border-radius:14px;' +
        'background:transparent;color:#303030;text-decoration:none;white-space:nowrap;' +
        'user-select:none;z-index:100001;';
    // 自动补全用一点蓝色底区分：它是「标注完成之后」的动作，和拆帧/打包分开
    var FILL_HEADER_CSS = HEADER_CSS.replace('background:transparent;',
        'background:rgba(57,135,229,.14);border:1px solid rgba(57,135,229,.45);');
    // 无顶栏页面（登录页）：右上角深色悬浮，贴在语言切换左侧
    var FLOAT_CSS = 'position:fixed;z-index:100001;display:inline-flex;align-items:center;gap:5px;' +
        'font:13px/1 sans-serif;padding:7px 13px;border-radius:8px;' +
        'background:rgba(20,20,20,.72);color:#fff;text-decoration:none;white-space:nowrap;' +
        'user-select:none;box-shadow:0 2px 8px rgba(0,0,0,.35);';
    var FILL_FLOAT_CSS = FLOAT_CSS.replace('background:rgba(20,20,20,.72);',
        'background:rgba(57,135,229,.85);');

    function styleAbstract(a, css, inHeader, leftOf) {
        a.style.cssText = css;
        if (!inHeader && leftOf) {
            var r = leftOf.getBoundingClientRect();
            if (r.width) {
                a.style.top = Math.max(4, Math.round(r.top)) + 'px';
                a.style.right = Math.max(4, Math.round(window.innerWidth - r.left + 8)) + 'px';
            }
        }
    }

    // 两个入口是同一个 Web 服务，探一次就够了；没起就一起变灰
    var probed = false;
    function probe() {
        if (probed) { return; }
        probed = true;
        fetch(url, { mode: 'no-cors' })
            .then(function () { /* no-cors 的响应不透明，能连上就行 */ })
            .catch(function () {
                [LINK_ID, FILL_ID].forEach(function (id) {
                    var a = document.getElementById(id);
                    if (!a) { return; }
                    a.style.opacity = '.5';
                    a.title = url + '（没起：先跑 python webui/server.py --port ' + PORT + '）';
                });
            });
    }

    function place() {
        var sw = document.getElementById(SW_ID);
        if (!sw) { return; }                    // 语言切换还没挂，下一轮再来

        var a = document.getElementById(LINK_ID);
        if (!a) {
            a = makeLink(LINK_ID, url, '\u2699', '拆帧 / 打包工具', 'Frame & pack tools');
            (document.body || document.documentElement).appendChild(a);
        }
        var f = document.getElementById(FILL_ID);
        if (!f) {
            f = makeLink(FILL_ID, fillUrl, '\u2714', '自动补全', 'Auto-fill GT');
            (document.body || document.documentElement).appendChild(f);
        }
        probe();

        var inHeader = !!sw.parentNode && sw.classList.contains(HEADER_FLAG);
        var wantParent = inHeader ? sw.parentNode : document.body;
        // 顶栏里要求 [自动补全][拆帧/打包][中/EN]；悬浮时 DOM 顺序不影响，但同样依次插到前面
        if (a.parentNode !== wantParent || (inHeader && a.nextSibling !== sw)) {
            wantParent.insertBefore(a, sw);
        }
        if (f.parentNode !== wantParent || (inHeader && f.nextSibling !== a)) {
            wantParent.insertBefore(f, a);
        }

        styleAbstract(a, inHeader ? HEADER_CSS : FLOAT_CSS, inHeader, sw);
        // 悬浮态：自动补全贴在「拆帧 / 打包」左侧，用它的实际位置算 right
        styleAbstract(f, inHeader ? FILL_HEADER_CSS : FILL_FLOAT_CSS, inHeader, a);
    }

    var scheduled = false;
    function schedule() {
        if (scheduled) { return; }
        scheduled = true;
        requestAnimationFrame(function () {
            scheduled = false;
            place();
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', schedule);
    } else {
        schedule();
    }
    new MutationObserver(schedule).observe(document.documentElement, {
        childList: true, subtree: true,
    });
    window.addEventListener('resize', schedule);
})();
