const ALPHA_RE = /^[a-z]+$/;
const VOWEL_GROUP_RE = /[aeiouy]+/g;
const HARSH_CLUSTER_RE = /[bcdfghjklmnpqrstvwxz]{4,}|(.)\1\1/;

export function normalizeName(raw) {
  return String(raw ?? "").trim().toLowerCase();
}

export function countSyllables(raw) {
  const word = normalizeName(raw).replace(/[^a-z]/g, "");
  if (!word) return 0;
  if (word.length <= 3) return 1;
  const trimmed = word.endsWith("e") && !word.endsWith("le") ? word.slice(0, -1) : word;
  const groups = trimmed.match(VOWEL_GROUP_RE);
  return Math.max(1, groups ? groups.length : 1);
}

export function isPronounceable(raw) {
  const word = normalizeName(raw);
  if (!ALPHA_RE.test(word) || word.length < 3) return false;
  if (!/[aeiouy]/.test(word)) return false;
  if (HARSH_CLUSTER_RE.test(word)) return false;
  return true;
}

export function scoreName(raw) {
  const name = normalizeName(raw);
  const length = name.length;
  const syllables = countSyllables(name);
  const pronounceable = isPronounceable(name);

  if (!pronounceable) {
    return { name, length, syllables, pronounceable, score: 0 };
  }

  let score = 100;
  if (length < 4) score -= 12;
  else if (length > 8) score -= (length - 8) * 10;

  if (syllables > 2) score -= (syllables - 2) * 14;
  if (/[qxz]/.test(name)) score -= 6;
  if (/^[a-z]+[aeiou]$/.test(name)) score += 4;

  score = Math.max(0, Math.min(100, score));
  return { name, length, syllables, pronounceable, score };
}

export function rankNames(words) {
  return [...words]
    .map(scoreName)
    .sort(
      (a, b) =>
        Number(b.pronounceable) - Number(a.pronounceable) ||
        b.score - a.score ||
        a.length - b.length ||
        a.name.localeCompare(b.name)
    );
}

export function formatTable(results) {
  const header = "NAME         LEN  SYL  OK     SCORE";
  const rows = results.map((r) => {
    const name = r.name.padEnd(12);
    const len = String(r.length).padStart(3);
    const syl = String(r.syllables).padStart(3);
    const ok = (r.pronounceable ? "yes" : "no").padEnd(5);
    const score = String(r.score).padStart(5);
    return `${name} ${len}  ${syl}  ${ok} ${score}`;
  });
  return [header, ...rows].join("\n");
}
