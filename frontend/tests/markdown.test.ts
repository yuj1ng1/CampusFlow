import { describe, expect, it } from 'vitest'
import { renderMarkdown } from '../src/utils/markdown'

describe('安全 Markdown', () => {
  it('原始标签、事件属性和非 HTTP 链接不会成为可执行节点', () => {
    const text = [
      '<script>example()</script>',
      '<img src="/fixture" onerror="example()">',
      '[受限链接](javascript:void(0))',
      '![禁止自动加载](https://example.com/image.png)',
      '[公开制度](https://example.com/policy)',
    ].join('\n\n')
    const content = renderMarkdown(text)
    expect(content.querySelector('script, img, [onerror], a[href^="javascript:"]')).toBeNull()
    expect(content.querySelectorAll('a')).toHaveLength(1)
    expect(content.querySelector('a')?.getAttribute('rel')).toBe('noopener noreferrer')
  })

  it('保留完整表头、正文行、规范化引用和旧式数字角标', () => {
    const text = '| 条件 | 数值 |\n| --- | --- |\n| 创新学分 | 2 |\n\n《制度》[chunk_14]、参见[1]。'
    const content = renderMarkdown(text, [14], true)
    expect(content.querySelectorAll('thead th')).toHaveLength(2)
    expect(content.querySelector('tbody td')?.textContent).toBe('创新学分')
    expect(
      Array.from(content.querySelectorAll('button')).map((button) => button.dataset.citationId),
    ).toEqual(['14', '14'])
    expect(content.querySelector('button')?.getAttribute('aria-label')).toBe('查看引用 14')
  })

  it('原文、代码和已有链接中不会插入引用按钮', () => {
    expect(renderMarkdown('[chunk_14]').querySelector('button')).toBeNull()
    const content = renderMarkdown(
      '`[chunk_14]` [标签 [chunk_14]](https://example.com/)',
      [14],
      true,
    )
    expect(content.querySelector('code')?.textContent).toBe('[chunk_14]')
    expect(content.querySelector('a button')).toBeNull()
  })
})
