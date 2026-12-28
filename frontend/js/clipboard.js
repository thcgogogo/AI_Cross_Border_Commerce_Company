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

// Copies, and says so on the button for a moment. `words`: before, done, failed. Returns whether it worked.
export async function copyFrom(button, text, words = ["复制", "已复制", "请手动复制"]) {
  const done = await copyText(text);
  button.textContent = done ? words[1] : words[2];
  setTimeout(() => { button.textContent = words[0]; }, 1500);
  return done;
}
