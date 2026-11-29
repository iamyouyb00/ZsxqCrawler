/**
 * 知识星球内容渲染工具。
 *
 * 安全边界：输入中的普通 HTML 一律按文本转义，只有白名单 <e .../> 标签会被
 * 解析为受控 HTML。所有解码后的文本与 URL 都必须重新转义/校验后才能输出。
 */

const ZSXQ_ELEMENT_PATTERN = /<e(?=\s)((?:[^>"']|"[^"]*"|'[^']*')*)\/>/gi;
const ATTRIBUTE_PATTERN = /([^\s=]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
const HTML_ESCAPE_MAP: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
};

type TextStyleElement = {
  kind: 'text-style';
  tag: 'strong' | 'em' | 'del' | 'u';
  text: string;
};

type HashtagElement = {
  kind: 'hashtag';
  text: string;
  href: string;
};

type MentionElement = {
  kind: 'mention';
  text: string;
};

type LinkElement = {
  kind: 'link';
  text: string;
  href: string;
  isZsxqLink: boolean;
};

type ContentElement = TextStyleElement | HashtagElement | MentionElement | LinkElement;

type ContentToken =
  | { kind: 'text'; value: string }
  | { kind: 'element'; element: ContentElement };

function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (character) => HTML_ESCAPE_MAP[character]);
}

function decodeTitle(encodedTitle: string): string {
  try {
    return decodeURIComponent(encodedTitle);
  } catch {
    return encodedTitle;
  }
}

function parseAttributes(source: string): Map<string, string> | null {
  const attributes = new Map<string, string>();
  const pattern = new RegExp(ATTRIBUTE_PATTERN.source, 'g');
  let cursor = 0;
  let match: RegExpExecArray | null;

  while ((match = pattern.exec(source)) !== null) {
    if (source.slice(cursor, match.index).trim() !== '') {
      return null;
    }

    const name = match[1].toLowerCase();
    if (attributes.has(name)) {
      return null;
    }

    attributes.set(name, match[2] ?? match[3] ?? '');
    cursor = pattern.lastIndex;
  }

  if (source.slice(cursor).trim() !== '') {
    return null;
  }

  return attributes;
}

function hasOnlyAttributes(attributes: Map<string, string>, allowed: string[]): boolean {
  if (attributes.size !== allowed.length) {
    return false;
  }
  return allowed.every((name) => attributes.has(name));
}

function parseHttpUrl(value: string): URL | null {
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url : null;
  } catch {
    return null;
  }
}

function isZsxqHostname(hostname: string): boolean {
  const normalized = hostname.toLowerCase();
  return normalized === 'zsxq.com' || normalized.endsWith('.zsxq.com');
}

function createContentElement(attributes: Map<string, string>): ContentElement | null {
  const type = attributes.get('type');

  switch (type) {
    case 'text_bold':
    case 'text_italic':
    case 'text_strikethrough':
    case 'text_underline': {
      if (!hasOnlyAttributes(attributes, ['type', 'title'])) {
        return null;
      }
      const tag = {
        text_bold: 'strong',
        text_italic: 'em',
        text_strikethrough: 'del',
        text_underline: 'u',
      } as const;
      return {
        kind: 'text-style',
        tag: tag[type],
        text: decodeTitle(attributes.get('title') ?? ''),
      };
    }

    case 'hashtag': {
      if (!hasOnlyAttributes(attributes, ['type', 'hid', 'title'])) {
        return null;
      }
      const cleanTitle = decodeTitle(attributes.get('title') ?? '').replace(/^#+|#+$/g, '');
      const hid = decodeTitle(attributes.get('hid') ?? '');
      const href = `https://wx.zsxq.com/tags/${encodeURIComponent(cleanTitle)}/${encodeURIComponent(hid)}`;
      const parsedUrl = parseHttpUrl(href);
      if (!parsedUrl) {
        return null;
      }
      return {
        kind: 'hashtag',
        text: `\n#${cleanTitle}`,
        href: parsedUrl.href,
      };
    }

    case 'mention': {
      if (!hasOnlyAttributes(attributes, ['type', 'uid', 'title'])) {
        return null;
      }
      const cleanTitle = decodeTitle(attributes.get('title') ?? '').replace(/^@+/, '');
      return {
        kind: 'mention',
        text: `\n@${cleanTitle}`,
      };
    }

    case 'web_url':
    case 'web': {
      if (!hasOnlyAttributes(attributes, ['type', 'href', 'title'])) {
        return null;
      }
      const parsedUrl = parseHttpUrl(decodeTitle(attributes.get('href') ?? ''));
      if (!parsedUrl) {
        return null;
      }
      return {
        kind: 'link',
        text: decodeTitle(attributes.get('title') ?? ''),
        href: parsedUrl.href,
        isZsxqLink: isZsxqHostname(parsedUrl.hostname),
      };
    }

    default:
      return null;
  }
}

function tokenizeContent(content: string): ContentToken[] {
  const tokens: ContentToken[] = [];
  const pattern = new RegExp(ZSXQ_ELEMENT_PATTERN.source, 'gi');
  let cursor = 0;
  let match: RegExpExecArray | null;

  while ((match = pattern.exec(content)) !== null) {
    if (match.index > cursor) {
      tokens.push({ kind: 'text', value: content.slice(cursor, match.index) });
    }

    const attributes = parseAttributes(match[1]);
    const element = attributes ? createContentElement(attributes) : null;
    if (element) {
      tokens.push({ kind: 'element', element });
    } else {
      // 无法解析或不在白名单内的 <e> 标签也按普通文本显示，不能局部拼接原始 HTML。
      tokens.push({ kind: 'text', value: match[0] });
    }
    cursor = pattern.lastIndex;
  }

  if (cursor < content.length) {
    tokens.push({ kind: 'text', value: content.slice(cursor) });
  }

  return tokens;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function renderTextToken(value: string, searchTerm?: string): string {
  if (!searchTerm) {
    return escapeHtml(value);
  }

  const regex = new RegExp(`(${escapeRegExp(searchTerm)})`, 'gi');
  return value
    .split(regex)
    .map((part, index) => {
      const escapedPart = escapeHtml(part);
      return index % 2 === 1
        ? `<mark style="background-color: #fef08a; color: #000; padding: 0 2px; border-radius: 2px;">${escapedPart}</mark>`
        : escapedPart;
    })
    .join('');
}

function renderLinkIcon(isZsxqLink: boolean): string {
  if (isZsxqLink) {
    return '<img src="https://zsxq.com/assets/img/zsxq_logo@2x.png" alt="知识星球" style="display: inline-block; width: 16px; height: 16px; margin-right: 4px; vertical-align: middle; filter: brightness(0) saturate(100%) invert(47%) sepia(69%) saturate(959%) hue-rotate(121deg) brightness(98%) contrast(86%);" />';
  }

  return '<svg style="display: inline-block; width: 16px; height: 16px; margin-right: 4px; vertical-align: middle;" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14"></path></svg>';
}

function renderElement(
  element: ContentElement,
  renderText: (value: string) => string = escapeHtml,
): string {
  switch (element.kind) {
    case 'text-style':
      return `<${element.tag}>${renderText(element.text)}</${element.tag}>`;
    case 'hashtag':
      return `<br><a href="${escapeHtml(element.href)}" target="_blank" rel="noopener noreferrer" class="text-blue-600 hover:text-blue-800 font-medium no-underline transition-colors">#${renderText(element.text.slice(2))}</a>`;
    case 'mention':
      return `<br><span class="text-green-600 font-medium">@${renderText(element.text.slice(2))}</span>`;
    case 'link':
      return `<span style="display: inline-flex; align-items: center; vertical-align: middle;"><a href="${escapeHtml(element.href)}" target="_blank" rel="noopener noreferrer" style="display: inline-flex; align-items: center; text-decoration: none; color: #2563eb;">${renderLinkIcon(element.isZsxqLink)}<span style="vertical-align: middle;">${renderText(element.text)}</span></a></span>`;
  }
}

/**
 * 渲染知识星球内容。普通文本始终转义，搜索高亮只作用于文本 token。
 */
export function renderZsxqContent(content: string, searchTerm?: string): string {
  if (!content) return '';

  return tokenizeContent(content)
    .map((token) => token.kind === 'text'
      ? renderTextToken(token.value, searchTerm)
      : renderElement(token.element, (value) => renderTextToken(value, searchTerm)))
    .join('');
}

/**
 * 把 HTML 中残留的 `\n` 显式替换为 `<br/>`，并归一连续多余的 `<br/>`。
 */
function normalizeLineBreaks(html: string): string {
  if (!html) return html;
  let out = html.replace(/\r\n?/g, '\n');
  out = out.replace(/\n/g, '<br/>');
  out = out.replace(/(?:<br\s*\/?\s*>\s*){3,}/gi, '<br/><br/>');
  return out;
}

/** 为 React 组件提供安全 HTML。 */
export function createSafeHtml(content: string) {
  return { __html: normalizeLineBreaks(renderZsxqContent(content)) };
}

/** 提取最终展示的纯文本，保留换行信息。 */
export function extractPlainText(content: string): string {
  if (!content) return '';

  return tokenizeContent(content)
    .map((token) => token.kind === 'text' ? token.value : token.element.text)
    .join('')
    .replace(/\r\n?/g, '\n')
    .trim();
}

/** 高亮普通文本；输入永远按文本处理，不会解析或破坏 HTML 标签。 */
export function highlightSearchTerm(content: string, searchTerm: string): string {
  if (!content || !searchTerm) return escapeHtml(content);
  return renderTextToken(content, searchTerm);
}

/** 为 React 组件提供带搜索高亮的安全 HTML。 */
export function createSafeHtmlWithHighlight(content: string, searchTerm?: string) {
  return { __html: normalizeLineBreaks(renderZsxqContent(content, searchTerm)) };
}
