// ===========================================================================
// password.js — 修改密码 in 设置. The old password is asked for, every other device is signed out
// and this one stays signed in.
// ===========================================================================
import * as api from "../api.js";
import { esc } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { state } from "../state.js";
import { passwordByEmail } from "./auth.js";

const HTML = (email) => `<section class="card"><h3 class="acq-h">修改密码</h3>
      <p class="muted">修改后，其他设备会退出登录，这台设备不受影响。忘记了现在的密码，${passwordByEmail()
    ? "请退出登录，再在登录框点「忘记密码？」。" : "请向站点所有者要一个重置链接。"}</p>
      <form>
        <input type="email" value="${esc(email)}" autocomplete="username" readonly hidden>
        <label class="field-label" for="pwOld">现在的密码</label>
        <input class="field-input" type="password" id="pwOld" autocomplete="current-password" required>
        <label class="field-label" for="pwNew">新密码 <span class="field-optional">（至少 8 位）</span></label>
        <input class="field-input" type="password" id="pwNew" autocomplete="new-password" required>
        <label class="field-label" for="pwAgain">再输入一次新密码</label>
        <input class="field-input" type="password" id="pwAgain" autocomplete="new-password" required>
        <div class="usage-acts"><button type="submit" class="ghost-btn">修改密码</button></div>
        <p class="form-ok" role="status" hidden></p><p class="form-error" role="alert" hidden></p>
      </form></section>`;

export function mountPassword(el) {
  el.innerHTML = HTML(state.account ? state.account.email : "");
  const form = el.querySelector("form");
  const button = form.querySelector("button");
  const say = (text, ok = false) => {
    for (const [name, shown] of [[".form-ok", ok], [".form-error", !ok]]) {
      const p = form.querySelector(name);
      p.hidden = !shown || !text;
      p.textContent = text;
    }
  };
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const [old, next, again] = ["#pwOld", "#pwNew", "#pwAgain"].map((id) => form.querySelector(id).value);
    if (next.length < 8) { say("新密码至少 8 位。"); return; }
    if (next !== again) { say("两次输入的新密码不一样。"); return; }
    say("");
    button.disabled = true;
    try {
      await api.changePassword(old, next);
      form.reset();
      say("密码已修改。其他设备已退出登录。", true);
    } catch (err) {
      if (isAuthError(err)) { requestLogin(); return; }
      say(err.status ? err.message : "网络似乎断开了，请再试一次。");
    } finally {
      button.disabled = false;
    }
  });
}
