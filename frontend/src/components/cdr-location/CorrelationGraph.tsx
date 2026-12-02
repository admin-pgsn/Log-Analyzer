/**
 * Dependency-free SVG correlation graph (D3-05): identifiers (left) linked to the shared
 * serving-tower sites/cells (right) returned by the server. It only redraws the API result -
 * nothing is computed or inferred - and an edge means "served by the same tower/site in the
 * period", not contact, meeting or co-location. Identifier values are never drawn (labels are
 * "Identifier n"). A table with the same data is always shown next to it.
 */
export type GraphLink = { entity: number; target: string; weight: number };
export type GraphTarget = { key: string; label: string };

export const MAX_GRAPH_TARGETS = 30;

const ROW = 34;
const WIDTH = 640;
const LEFT_X = 150;
const RIGHT_X = 470;

export function CorrelationGraph({
  entityLabels,
  targets,
  links,
}: {
  entityLabels: string[];
  targets: GraphTarget[];
  links: GraphLink[];
}) {
  const shown = targets.slice(0, MAX_GRAPH_TARGETS);
  const keys = new Set(shown.map((t) => t.key));
  const visible = links.filter((l) => keys.has(l.target) && l.entity >= 0 && l.entity < entityLabels.length);
  const rows = Math.max(entityLabels.length, shown.length, 1);
  const height = rows * ROW + 20;
  const entityY = (i: number) => 20 + i * ((height - 40) / Math.max(entityLabels.length - 1, 1));
  const targetY = (i: number) => 20 + i * ((height - 40) / Math.max(shown.length - 1, 1));
  const targetIndex = new Map(shown.map((t, i) => [t.key, i]));
  return (
    <figure className="correlation-graph" data-section="correlation-graph">
      <svg viewBox={`0 0 ${WIDTH} ${height}`} role="img" aria-labelledby="corr-graph-title corr-graph-desc">
        <title id="corr-graph-title">Shared serving-tower graph</title>
        <desc id="corr-graph-desc">
          {`${entityLabels.length} identifiers linked to ${shown.length} shared sites or cells (${visible.length} links).`}
        </desc>
        {visible.map((l, i) => (
          <line
            key={i}
            className="graph-edge"
            data-edge={`${l.entity}:${l.target}`}
            x1={LEFT_X}
            y1={entityY(l.entity)}
            x2={RIGHT_X}
            y2={targetY(targetIndex.get(l.target) ?? 0)}
          >
            <title>{`${entityLabels[l.entity]} – ${l.weight} event(s)`}</title>
          </line>
        ))}
        {entityLabels.map((label, i) => (
          <g key={`e${i}`}>
            <circle className="graph-entity" cx={LEFT_X} cy={entityY(i)} r={8} />
            <text className="graph-label" x={LEFT_X - 14} y={entityY(i) + 4} textAnchor="end">
              {label}
            </text>
          </g>
        ))}
        {shown.map((t, i) => (
          <g key={t.key}>
            <rect className="graph-site" x={RIGHT_X - 7} y={targetY(i) - 7} width={14} height={14} />
            <text className="graph-label" x={RIGHT_X + 14} y={targetY(i) + 4}>
              {t.label}
            </text>
          </g>
        ))}
      </svg>
      <figcaption className="sub">
        #n = Identifier n of the query. An edge means the identifier was served by that tower or site in the period –
        an indicator for review, not contact or a meeting.
        {targets.length > shown.length ? ` Showing the first ${shown.length} of ${targets.length} shared sites; the table lists all.` : ""}
      </figcaption>
    </figure>
  );
}
