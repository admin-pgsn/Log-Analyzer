import "@xyflow/react/dist/style.css";
import "../../styles/cdr-search/styles.css";

import { useEffect, useState } from "react";

import App from "./App";
import { loadProfile } from "../../api/cdr-search/client";

let profileLoaded: Promise<unknown> | null = null;

/** The search & analytics screens. The display zone and label (GET /api/profile) come from the API before the first render. */
export default function SearchModule() {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    profileLoaded ??= loadProfile();
    let live = true;
    void profileLoaded.finally(() => live && setReady(true));
    return () => {
      live = false;
    };
  }, []);
  return ready ? <App /> : null;
}
