// 3.13.0 T1.5 — the caption editor's "Маска" mode must use the SERVER's
// template lexicon ({source_title}, {date}, ...), identical to
// rules.render_template (unknown vars -> ''). The old client used a private
// {{TITLE}} lexicon the server never understood: a mask was saved and
// delivered as a literal string with {{TITLE}} intact.
import { test } from 'node:test';
import assert from 'node:assert/strict';

const mod = await import('../static/ui-posts.js');
const { applyTemplate } = mod.default || mod;

const post = {
  caption: 'orig caption',
  ts: 1747038600,
  source: { title: 'My Channel', username: 'mychan' },
};

test('applyTemplate substitutes the server lexicon (3.13.0 T1.5)', () => {
  const out = applyTemplate('{source_title} / {source_username} / {original_caption}', post);
  assert.equal(out, 'My Channel / mychan / orig caption');
});

test('applyTemplate renders date/time from the post timestamp', () => {
  const out = applyTemplate('{date} {time}', post);
  const d = new Date(post.ts * 1000);
  const pad = (n) => (n < 10 ? '0' : '') + n;
  const expected = `${d.getDate()}.${pad(d.getMonth() + 1)}.${d.getFullYear()} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  assert.equal(out, expected);
});

test('applyTemplate maps unknown vars to empty (server parity)', () => {
  assert.equal(applyTemplate('x{nope}y{source_title}', post), 'xyMy Channel');
});

test('applyTemplate leaves non-mask text untouched', () => {
  assert.equal(applyTemplate('Просто текст без переменных', post), 'Просто текст без переменных');
});

test('applyTemplate renders source_link', () => {
  assert.equal(applyTemplate('{source_link}', post), 'https://t.me/mychan');
});
