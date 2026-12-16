import assert from 'node:assert/strict';
import test from 'node:test';
import {
  createSafeHtml,
  createSafeHtmlWithHighlight,
  extractPlainText,
  renderZsxqContent,
} from '../../frontend/src/lib/zsxq-content-renderer.ts';

test('普通 HTML 与 onerror 属性只作为转义文本显示', () => {
  const rendered = renderZsxqContent('<img src=x onerror="alert(1)">A & B');

  assert.equal(
    rendered,
    '&lt;img src=x onerror=&quot;alert(1)&quot;&gt;A &amp; B',
  );
  assert.doesNotMatch(rendered, /<img/i);
  assert.doesNotMatch(rendered, /onerror="/i);
});

test('未知 HTML 与未知 e 标签按文本显示', () => {
  assert.equal(
    renderZsxqContent('<script>alert(1)</script>'),
    '&lt;script&gt;alert(1)&lt;/script&gt;',
  );
  assert.equal(
    renderZsxqContent('<e type="unknown" title="x" />'),
    '&lt;e type=&quot;unknown&quot; title=&quot;x&quot; /&gt;',
  );
});

test('白名单文本标签会解码标题并重新转义', () => {
  assert.equal(
    renderZsxqContent('<e type="text_bold" title="%3Cb%3Ebold%3C%2Fb%3E%20%26%20more" />'),
    '<strong>&lt;b&gt;bold&lt;/b&gt; &amp; more</strong>',
  );
  assert.equal(
    renderZsxqContent('<e type="text_italic" title="i" /><e type="text_strikethrough" title="s" /><e type="text_underline" title="u" />'),
    '<em>i</em><del>s</del><u>u</u>',
  );
});

test('hashtag 与 mention 生成安全链接和文本', () => {
  const hashtag = renderZsxqContent('<e type="hashtag" hid="42" title="%23tag" />');
  assert.match(hashtag, /href="https:\/\/wx\.zsxq\.com\/tags\/tag\/42"/);
  assert.match(hashtag, />#tag<\/a>$/);

  assert.equal(
    renderZsxqContent('<e type="mention" uid="7" title="%40Alice" />'),
    '<br><span class="text-green-600 font-medium">@Alice</span>',
  );
});

test('web 链接仅允许解析后的 http/https URL', () => {
  const unsafe = renderZsxqContent('<e type="web_url" href="javascript:alert(1)" title="bad" />');
  assert.doesNotMatch(unsafe, /<a\b/i);
  assert.doesNotMatch(unsafe, /href="/i);
  assert.match(unsafe, /&lt;e type=&quot;web_url&quot;/);

  const safe = renderZsxqContent('<e type="web" href="https%3A%2F%2Fexample.com%2Fa%3Fx%3D1%26y%3D2" title="%3Cok%3E" />');
  assert.match(safe, /href="https:\/\/example\.com\/a\?x=1&amp;y=2"/);
  assert.match(safe, />&lt;ok&gt;<\/span>/);
  assert.doesNotMatch(safe, /javascript:/i);
});

test('搜索高亮只处理文本节点且不破坏生成标签', () => {
  const rendered = createSafeHtmlWithHighlight(
    'hello <e type="text_bold" title="hello" />',
    'hello',
  ).__html;

  assert.match(rendered, /^<mark[^>]*>hello<\/mark> <strong><mark[^>]*>hello<\/mark><\/strong>$/);

  const tagNameSearch = createSafeHtmlWithHighlight(
    '<e type="text_bold" title="hello" />',
    'strong',
  ).__html;
  assert.equal(tagNameSearch, '<strong>hello</strong>');
});

test('extractPlainText 保留白名单文本与换行', () => {
  assert.equal(
    extractPlainText('first\n<e type="text_bold" title="second%20%26%20third" /><e type="hashtag" hid="42" title="%23tag" />'),
    'first\nsecond & third\n#tag',
  );
});

test('createSafeHtml 将文本换行归一为 br', () => {
  assert.deepEqual(createSafeHtml('a\r\nb\n\nc'), { __html: 'a<br/>b<br/><br/>c' });
});
