import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { BASE_PATH } from "./utils/basePath"; // CDR-HOST

import { App } from "./App";
import "./styles/global.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter basename={BASE_PATH || undefined}>{/* CDR-HOST: served under /cdr-ui/ */}
      <App />
    </BrowserRouter>
  </StrictMode>,
);
