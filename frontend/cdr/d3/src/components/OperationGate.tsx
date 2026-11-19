import type { ReactNode } from "react";

/**
 * OperationGate (Phase 0 Step 9) - ALWAYS unavailable.
 *
 * The client never makes authorization decisions. There is no approved backend contract
 * that reports decisions to the frontend, so this component accepts no decision input and
 * never renders its children: wrapped actions cannot be seen, focused or executed. A typed
 * decision input may be added only after such a contract is approved.
 */
export function OperationGate({ operation }: { operation: string; children?: ReactNode }) {
  return (
    <span
      className="operation-gate operation-unavailable"
      role="note"
      aria-disabled="true"
      data-operation={operation}
    >
      {operation}: unavailable – no approved backend decision contract
    </span>
  );
}
