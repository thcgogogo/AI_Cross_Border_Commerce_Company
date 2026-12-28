// ===========================================================================
// mail_link.js — a link that opens the reader's own mail program with a letter already in it.
//
// The whole letter travels inside the link, and a Chinese character takes nine characters there.
// Chrome on Windows opened nothing at all above 2,048 characters, without a word, and Outlook has
// been seen to cut a letter at about 1,800. So a longer one stays out of the link: `whole` is false,
// only the subject is in it, and the caller copies the text for pasting.
// ===========================================================================
const LONGEST = 1800;

export function mailLink(subject, text) {
  const start = `mailto:?subject=${encodeURIComponent(subject)}`;
  const full = `${start}&body=${encodeURIComponent(text.replace(/\r\n|\r|\n/g, "\r\n"))}`;
  return full.length <= LONGEST ? { href: full, whole: true } : { href: start, whole: false };
}
