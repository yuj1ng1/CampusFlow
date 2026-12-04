import DOMPurify from 'dompurify'
import MarkdownIt from 'markdown-it'

interface CitationOptions {
  enabled: boolean
  ids: number[]
}

const markdown = new MarkdownIt({ html: false, breaks: true })
markdown.validateLink = (url) => /^https?:\/\//i.test(url)
markdown.renderer.rules.image = (tokens, index) => markdown.utils.escapeHtml(tokens[index].content)

markdown.renderer.rules.link_open = (tokens, index, options, _env, renderer) => {
  tokens[index].attrSet('target', '_blank')
  tokens[index].attrSet('rel', 'noopener noreferrer')
  return renderer.renderToken(tokens, index, options)
}

markdown.inline.ruler.after('link', 'campusflow_citation', (state, silent) => {
  const options = state.env as CitationOptions
  const insideLink =
    'linkLevel' in state && typeof state.linkLevel === 'number' && state.linkLevel > 0
  if (!options.enabled || insideLink || state.src.charCodeAt(state.pos) !== 91) return false
  const match = /^\[(chunk_)?(\d{1,16})\]/.exec(state.src.slice(state.pos, state.pos + 24))
  if (!match) return false

  const [, prefix, number] = match
  const value = Number(number)
  if (!Number.isSafeInteger(value) || value < 1) return false
  // 流式正文使用 chunk_ID。旧式数字引用先匹配实际 ID，再按本轮来源顺序定位。
  const chunkId = prefix || options.ids.includes(value) ? value : options.ids[value - 1]
  if (!chunkId) return false

  if (!silent) {
    const token = state.push('campusflow_citation', 'button', 0)
    token.meta = { chunkId, label: value }
  }
  state.pos += match[0].length
  return true
})

markdown.renderer.rules.campusflow_citation = (tokens, index) => {
  const { chunkId, label } = tokens[index].meta as { chunkId: number; label: number }
  return (
    '<button type="button" class="citation-anchor" data-citation-id="' +
    chunkId +
    '" aria-label="查看引用 ' +
    label +
    '">[' +
    label +
    ']</button>'
  )
}

/** 只把净化后的 DOM 片段交给页面，禁用原始 HTML 和远程 Markdown 图片。 */
export function renderMarkdown(
  source: string,
  citationIds: number[] = [],
  citations = false,
): DocumentFragment {
  const html = markdown.render(source, {
    enabled: citations,
    ids: citationIds,
  } satisfies CitationOptions)
  return (
    DOMPurify.sanitize(html, {
      RETURN_DOM_FRAGMENT: true,
      ALLOWED_TAGS: [
        'p',
        'br',
        'hr',
        'strong',
        'em',
        's',
        'a',
        'code',
        'pre',
        'blockquote',
        'ul',
        'ol',
        'li',
        'h1',
        'h2',
        'h3',
        'h4',
        'h5',
        'h6',
        'table',
        'thead',
        'tbody',
        'tr',
        'th',
        'td',
        'button',
      ],
      ALLOWED_ATTR: [
        'href',
        'target',
        'rel',
        'title',
        'start',
        'type',
        'class',
        'data-citation-id',
        'aria-label',
      ],
      ALLOW_DATA_ATTR: false,
      ALLOW_ARIA_ATTR: false,
    }) ?? document.createDocumentFragment()
  )
}
