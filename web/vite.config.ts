import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"

export default defineConfig({
  plugins: [react()],
  build: {
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            {
              name: "markdown",
              test: /node_modules\/(?:react-markdown|remark-|micromark|mdast-|hast-|unified|vfile)/,
            },
            { name: "protocol", test: /src\/validate\.cjs/ },
          ],
        },
      },
    },
  },
})
