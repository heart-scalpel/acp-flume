import { memo } from "react"
import Markdown from "react-markdown"
import remarkGfm from "remark-gfm"
import { type Anchor, markQuotes } from "./points"

const plugins = [remarkGfm]

function Prose({ text, anchors }: { text: string; anchors?: Anchor[] }) {
  return (
    <div className="prose">
      <Markdown
        remarkPlugins={plugins}
        rehypePlugins={anchors?.length ? [[markQuotes, { anchors }]] : []}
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
