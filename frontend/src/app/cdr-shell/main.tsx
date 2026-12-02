import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";

import { CdrApp, markPage } from "./CdrApp";
import { pageOwner } from "./owner";

// Served by the host under /cdr-ui/ (Vite base); every call goes through its same-origin /api/cdr/* with the cdr_session cookie.
const basename = import.meta.env.BASE_URL.replace(/\/+$/, "");

// Before the first render, so the module's styles apply from the first paint.
markPage(pageOwner(window.location.pathname.slice(basename.length) || "/"));

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter basename={basename || undefined}>
      <CdrApp />
    </BrowserRouter>
  </StrictMode>,
);
