/* FuseLabel 极简注册 / 登录（纯运行时注入，不改镜像、不重编译）
 *
 * 原理：CVAT v2.83 的登录/注册是 React + Ant Design Form，字段和校验规则全部
 * 编译进 UI bundle，运行时改不了。这里不去碰 React 表单，而是：
 *   1) 用一个 fixed 全屏覆盖层盖住官方登录/注册页（不改 React 的 DOM 树，
 *      所以 React 重渲染不会把我们的界面冲掉）；
 *   2) 自己画一个只有「用户名 + 密码」两个框的表单；
 *   3) 直接调后端 /api/auth/register 与 /api/auth/login —— 绕过前端全部校验
 *      （First/Last name、Email、密码必须含大小写数字、登录两步式 Next）。
 *
 * 后端契约（cvat-core/src/server-proxy.ts）：
 *   注册 POST /api/auth/register
 *     { username, first_name, last_name, email, password1, password2, confirmations }
 *     - email 必填且唯一 → 这里自动派生 <用户名>@fuselabel.local
 *     - first_name / last_name 后端 required=False，填空串即可
 *     - password1 == password2
 *   登录 POST /api/auth/login  { username, password }
 *   两者成功后后端会建立 Django session（Set-Cookie），浏览器自动带上，
 *   直接 location.href='/' 即可进入系统。
 *
 *   !! Accept 契约（2026-11-26 修复）：CVAT 全局使用自定义渲染器
 *   application/vnd.cvat+json（/api/server/about 的 Content-Type 可验证），
 *   DRF 内容协商在视图执行前进行，只发 Accept: application/json 会被直接
 *   406 "Could not satisfy the request Accept header."，注册和登录都进不去。
 *   详见 submit() 的 headers。
 *
 * 后端放宽密码/用户名长度的可选补丁见 backend_overrides/（需重启 cvat_server）。
 * 本脚本单独使用时，密码仍受后端约束：>=8 位、非纯数字、非弱口令、不与用户名相似。
 *
 * 语言跟随 i18n-zh.js 的 localStorage 开关（cvatI18nLang）。
 */
(function () {
    'use strict';

    var LS_KEY = 'cvatI18nLang';
    var EMAIL_DOMAIN = 'fuselabel.local';
    var API = '/api';
    var OVERLAY_ID = 'skysieve-auth-overlay';
    var STYLE_ID = 'skysieve-auth-style';

    var T = {
        zh: {
            brand: 'FuseLabel 标注平台',
            loginTitle: '登录',
            registerTitle: '创建账号',
            loginSub: '输入用户名和密码即可',
            registerSub: '输入用户名和密码即可',
            username: '用户名',
            password: '密码',
            loginBtn: '登 录',
            registerBtn: '注 册',
            toRegister: '没有账号？去注册',
            toLogin: '已有账号？去登录',
            working: '处理中…',
            emptyUser: '请输入用户名',
            emptyPwd: '请输入密码',
            netError: '网络错误',
            fail: '操作失败',
            success: '成功，正在进入…',
            hint: '仅限内部使用 · FuseLabel',
        },
        en: {
            brand: 'FuseLabel Annotation',
            loginTitle: 'Sign in',
            registerTitle: 'Create account',
            loginSub: 'Username and password only',
            registerSub: 'Username and password only',
            username: 'Username',
            password: 'Password',
            loginBtn: 'Sign in',
            registerBtn: 'Sign up',
            toRegister: 'No account? Sign up',
            toLogin: 'Have an account? Sign in',
            working: 'Working…',
            emptyUser: 'Please enter a username',
            emptyPwd: 'Please enter a password',
            netError: 'Network error',
            fail: 'Failed',
            success: 'Success, redirecting…',
            hint: 'Internal use only · FuseLabel',
        },
    };

    function isZh() {
        try {
            var l = localStorage.getItem(LS_KEY);
            if (l) { return l === 'zh'; }
        } catch (e) { /* 隐私模式 */ }
        return ((navigator.language || '') + (navigator.userLanguage || ''))
            .toLowerCase().indexOf('zh') === 0;
    }

    function t(k) {
        var d = isZh() ? T.zh : T.en;
        return d[k] || T.en[k] || k;
    }

    var CSS = [
        '#' + OVERLAY_ID + '{position:fixed;inset:0;z-index:100000;display:flex;',
        'align-items:center;justify-content:center;background:#eef1f5;',
        'font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",',
        '"Microsoft YaHei",Arial,sans-serif;}',
        '.sk-card{width:372px;max-width:calc(100vw - 36px);background:#fff;',
        'border-radius:12px;box-shadow:0 10px 36px rgba(0,0,0,.13);',
        'padding:34px 30px 26px;box-sizing:border-box;}',
        '.sk-brand{font-size:12px;letter-spacing:.08em;color:#8c8c8c;',
        'text-align:center;margin:0 0 18px;text-transform:uppercase;}',
        '.sk-title{font-size:23px;font-weight:600;color:#1f1f1f;',
        'margin:0 0 6px;text-align:center;}',
        '.sk-sub{font-size:13px;color:#8c8c8c;text-align:center;margin:0 0 26px;}',
        '.sk-err{min-height:19px;color:#ff4d4f;font-size:13px;line-height:1.45;',
        'margin:0 0 9px;word-break:break-word;}',
        '.sk-field{width:100%;height:42px;border:1px solid #d9d9d9;border-radius:6px;',
        'padding:0 12px;font-size:14px;box-sizing:border-box;outline:none;',
        'margin-bottom:14px;background:#fff;color:#1f1f1f;transition:border-color .15s,box-shadow .15s;}',
        '.sk-field:focus{border-color:#1890ff;box-shadow:0 0 0 2px rgba(24,144,255,.15);}',
        '.sk-field::placeholder{color:#bfbfbf;}',
        '.sk-btn{width:100%;height:42px;border:0;border-radius:6px;background:#1890ff;',
        'color:#fff;font-size:15px;font-weight:500;cursor:pointer;margin-top:4px;',
        'transition:background .15s;}',
        '.sk-btn:hover{background:#40a9ff;}',
        '.sk-btn:disabled{background:#a0cfff;cursor:not-allowed;}',
        '.sk-foot{text-align:center;margin-top:20px;font-size:13px;}',
        '.sk-foot a{color:#1890ff;text-decoration:none;}',
        '.sk-foot a:hover{text-decoration:underline;}',
        '.sk-hint{font-size:12px;color:#bfbfbf;text-align:center;margin-top:24px;}',
    ].join('');

    function injectStyle() {
        if (document.getElementById(STYLE_ID)) { return; }
        var s = document.createElement('style');
        s.id = STYLE_ID;
        s.textContent = CSS;
        (document.head || document.documentElement).appendChild(s);
    }

    function getCookie(name) {
        try {
            var m = document.cookie.match(new RegExp('(^|;\\s*)' + name + '=([^;]*)'));
            return m ? decodeURIComponent(m[2]) : null;
        } catch (e) { return null; }
    }

    function formatError(data, status) {
        var suffix = ' (HTTP ' + status + ')';
        if (!data || typeof data !== 'object') { return t('fail') + suffix; }
        var keys = ['detail', 'non_field_errors', 'error', 'message',
                    'username', 'email', 'password1', 'password2'];
        for (var i = 0; i < keys.length; i++) {
            var v = data[keys[i]];
            if (v) { return Array.isArray(v) ? v.join(' ') : String(v); }
        }
        for (var k in data) {
            if (Object.prototype.hasOwnProperty.call(data, k)) {
                var v2 = data[k];
                if (typeof v2 === 'string') { return v2; }
                if (Array.isArray(v2)) { return v2.join(' '); }
            }
        }
        return t('fail') + suffix;
    }

    function makeInput(type, placeholder, autocomplete) {
        var el = document.createElement('input');
        el.type = type;
        el.placeholder = placeholder;
        el.autocomplete = autocomplete;
        el.className = 'sk-field';
        el.setAttribute('spellcheck', 'false');
        return el;
    }

    function deriveEmail(username) {
        // email 必填且唯一。用户名可能含中文/特殊字符，不能简单替换成 '_'
        // （"张三" 和 "李四" 会撞成同一个 email）。这里把非 ASCII 字符按
        // code point 转 _<hex>，既只含合法字符又保证唯一。
        var s = String(username);
        var out = '';
        for (var i = 0; i < s.length; i++) {
            var c = s.charCodeAt(i);
            if ((c >= 97 && c <= 122) || (c >= 48 && c <= 57) ||
                c === 46 || c === 45 || c === 95) {
                out += s[i];
            } else if (c >= 65 && c <= 90) {
                out += s[i].toLowerCase();
            } else {
                out += '_' + c.toString(16);
            }
        }
        if (!out) { out = 'user'; }
        if (out.length > 60) { out = out.slice(0, 60); }
        return out + '@' + EMAIL_DOMAIN;
    }

    function submit(mode, username, password, errBox, btn) {
        errBox.textContent = '';
        if (!username) { errBox.textContent = t('emptyUser'); return; }
        if (!password) { errBox.textContent = t('emptyPwd'); return; }
        if (btn.disabled) { return; }

        var body, url;
        if (mode === 'register') {
            url = API + '/auth/register';
            // 不要传 first_name / last_name：后端 RegisterSerializerEx 声明
            // required=False 但 allow_blank 也是 False，传 '' 会被 DRF 拒绝；
            // 不传时 get_cleaned_data() 会用 .get(..., "") 兜底，user 字段留空合法。
            body = {
                username: username,
                email: deriveEmail(username),
                password1: password,
                password2: password,
                confirmations: [],
            };
        } else {
            url = API + '/auth/login';
            // 与官方 login() 一致：含 @ 就当邮箱，否则当用户名
            var isEmail = username.indexOf('@') !== -1;
            body = isEmail ? { email: username, password: password }
                           : { username: username, password: password };
        }

        // CVAT v2.83 的 renderer 是 application/vnd.cvat+json，不是标准
        // application/json。DRF 的 perform_content_negotiation 早于视图逻辑，
        // 只发 json 会在到达 serializer 之前就 406。后两项为升级兼容兜底。
        var headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/vnd.cvat+json, application/json, */*'
        };
        var csrf = getCookie('csrftoken');
        if (csrf) { headers['X-CSRFToken'] = csrf; }

        btn.disabled = true;
        var idle = mode === 'login' ? t('loginBtn') : t('registerBtn');
        btn.textContent = t('working');

        fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: headers,
            body: JSON.stringify(body),
        }).then(function (r) {
            return r.json().catch(function () { return {}; })
                .then(function (d) { return { ok: r.ok, status: r.status, data: d }; });
        }).then(function (res) {
            if (res.ok) {
                errBox.style.color = '#52c41a';
                errBox.textContent = t('success');
                location.href = '/';
                return;
            }
            errBox.textContent = formatError(res.data, res.status);
        }).catch(function (e) {
            errBox.textContent = t('netError') + ': ' + ((e && e.message) ? e.message : e);
        }).then(function () {
            btn.disabled = false;
            btn.textContent = idle;
        });
    }

    function buildCard(mode) {
        var card = document.createElement('div');
        card.className = 'sk-card';
        card.setAttribute('data-skysieve-auth', mode);

        var brand = document.createElement('div');
        brand.className = 'sk-brand';
        brand.textContent = t('brand');

        var title = document.createElement('h1');
        title.className = 'sk-title';
        title.textContent = mode === 'login' ? t('loginTitle') : t('registerTitle');

        var sub = document.createElement('p');
        sub.className = 'sk-sub';
        sub.textContent = mode === 'login' ? t('loginSub') : t('registerSub');

        var form = document.createElement('form');
        form.setAttribute('novalidate', 'novalidate');
        form.autocomplete = mode === 'login' ? 'on' : 'new-password';

        var err = document.createElement('div');
        err.className = 'sk-err';
        err.setAttribute('role', 'alert');

        var u = makeInput('text', t('username'), 'username');
        var p = makeInput('password', t('password'),
                          mode === 'login' ? 'current-password' : 'new-password');

        var btn = document.createElement('button');
        btn.type = 'submit';
        btn.className = 'sk-btn';
        btn.textContent = mode === 'login' ? t('loginBtn') : t('registerBtn');

        form.appendChild(err);
        form.appendChild(u);
        form.appendChild(p);
        form.appendChild(btn);
        form.addEventListener('submit', function (e) {
            e.preventDefault();
            submit(mode, u.value.trim(), p.value, err, btn);
        });

        var foot = document.createElement('div');
        foot.className = 'sk-foot';
        var a = document.createElement('a');
        a.href = mode === 'login' ? '/auth/register' : '/auth/login';
        a.textContent = mode === 'login' ? t('toRegister') : t('toLogin');
        foot.appendChild(a);

        var hint = document.createElement('div');
        hint.className = 'sk-hint';
        hint.textContent = t('hint');

        card.appendChild(brand);
        card.appendChild(title);
        card.appendChild(sub);
        card.appendChild(form);
        card.appendChild(foot);
        card.appendChild(hint);
        return card;
    }

    var state = { mode: null, busy: false };

    function currentMode() {
        var path = location.pathname;
        if (/^\/auth\/login\/?$/.test(path)) { return 'login'; }
        if (/^\/auth\/register\/?$/.test(path)) { return 'register'; }
        return null;
    }

    function sync() {
        var mode = currentMode();
        var ov = document.getElementById(OVERLAY_ID);

        if (!mode) {
            if (ov) { ov.remove(); }
            state.mode = null;
            return;
        }
        injectStyle();
        if (state.mode === mode && ov) { return; }
        if (ov) { ov.remove(); }

        var node = document.createElement('div');
        node.id = OVERLAY_ID;
        node.appendChild(buildCard(mode));
        (document.body || document.documentElement).appendChild(node);
        state.mode = mode;
    }

    // React Router 用 history.pushState，不会触发 popstate，这里包一层兜底；
    // 再加一个低频轮询，覆盖任何边缘情况。覆盖层挂在 body 下、React 只管 #root，
    // 所以不会被 SPA 重渲染冲掉，无需 MutationObserver（也避免自激循环）。
    ['pushState', 'replaceState'].forEach(function (m) {
        try {
            var orig = history[m];
            history[m] = function () {
                var r = orig.apply(this, arguments);
                sync();
                return r;
            };
        } catch (e) { /* ignore */ }
    });
    window.addEventListener('popstate', sync);
    window.addEventListener('hashchange', sync);
    setInterval(sync, 400);
    sync();
})();
