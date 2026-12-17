import Markdown from "react-markdown"
import remarkGfm from "remark-gfm"

const plugins = [remarkGfm]

export default function Prose({ text }: { text: string }) {
  return (
    <div className="prose">
      <Markdown
        remarkPlugins={plugins}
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
