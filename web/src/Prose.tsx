import { memo, useContext } from "react"
import Markdown from "react-markdown"
import remarkGfm from "remark-gfm"
import { highlightSentences } from "./highlights"
import { RegisterAnswer, type Source } from "./Reader"

const plugins = [remarkGfm]

function Prose({ text, skipHighlights, ...source }: Source & { text: string; skipHighlights?: boolean }) {
  const register = useContext(RegisterAnswer)
  return (
    <div className="prose" ref={(body) => (body && !skipHighlights ? register?.(body, source) : undefined)}>
      <Markdown
        remarkPlugins={plugins}
        rehypePlugins={skipHighlights ? [] : [[highlightSentences, { summary: source.summary }]]}
        skipHtml
        disallowedElements={["img", "input", "form", "video", "audio", "iframe"]}
        components={{
          a: ({ href, children }) =>
            href && /^https?:\/\//i.test(href) ? (
              <a href={href} target="_blank" rel="noreferrer">
                {children}
              </a>
            ) : (
              <span>{children}</span>
            ),
        }}
      >
        {text}
      </Markdown>
    </div>
  )
}

export default memo(Prose)
