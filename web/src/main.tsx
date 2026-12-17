import { QueryClientProvider } from "@tanstack/react-query"
import { createRoot } from "react-dom/client"
import { App } from "./App"
import { queries } from "./api"
import "./style.css"

const root = document.getElementById("root")
if (!root) throw new Error("Missing app container")
createRoot(root).render(
  <QueryClientProvider client={queries}>
    <App />
  </QueryClientProvider>,
)
