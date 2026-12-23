// ===========================================================================
// clipboard.js — copy a text, also on a plain http address, where browsers offer no clipboard.
// ===========================================================================
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (e) {
    const box = Object.assign(document.createElement("textarea"), { value: text });
    document.body.append(box);
    box.select();
    const done = document.execCommand("copy");
    box.remove();
    return done;
  }
}

// Copies, and says so on the button for a moment.
export async function copyFrom(button, text) {
  const done = await copyText(text);
  button.textContent = done ? "已复制" : "请手动复制";
  setTimeout(() => { button.textContent = "复制"; }, 1500);
}
