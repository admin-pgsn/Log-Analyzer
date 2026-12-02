import { useEffect, useState } from "react";

import type { FetchLike } from "../../api/cdr-location/client";
import { fetchDataMode, type DataMode } from "../../api/cdr-location/health";

const TEXT: Record<DataMode | "checking", string> = {
  checking: "Checking data mode…",
  sample: "DEV-ONLY sign-in – development environment, synthetic demonstration data",
  "not-reported": "Data mode not reported by the API",
  unknown: "Data mode unknown",
  unavailable: "Data mode unknown – API unavailable",
};

/** Explicit data-mode state from the documented health endpoint; never assumes real data. */
export function DataModeBanner({ fetchImpl }: { fetchImpl?: FetchLike }) {
  const [mode, setMode] = useState<DataMode | "checking">("checking");
  useEffect(() => {
    let active = true;
    fetchDataMode(fetchImpl).then((result) => {
      if (active) setMode(result);
    });
    return () => {
      active = false;
    };
  }, [fetchImpl]);
  return (
    <div role="status" className={`data-mode-banner data-mode-${mode}`} data-mode={mode}>
      {TEXT[mode]}
    </div>
  );
}
