import type { FetchLike } from "../api/client";
import type { AuthSession } from "../auth/session";
import { DataModeBanner } from "../components/DataModeBanner";
import { ApproximateLocationNotice, IndicatorDisclaimer } from "../components/Notices";
import { AnomaliesScreen } from "../screens/AnomaliesScreen";
import { AuditScreen } from "../screens/AuditScreen";
import { CaseDashboard } from "../screens/CaseDashboard";
import { CoLocationScreen } from "../screens/CoLocationScreen";
import { CommonTowersScreen } from "../screens/CommonTowersScreen";
import { CustodyScreen } from "../screens/CustodyScreen";
import { EvidenceScreen } from "../screens/EvidenceScreen";
import { HomeScreen } from "../screens/HomeScreen";
import { GeoSearchScreen } from "../screens/GeoSearchScreen";
import { LocationMapScreen } from "../screens/LocationMapScreen";
import { MovementScreen } from "../screens/MovementScreen";
import { ReportsScreen } from "../screens/ReportsScreen";
import { SummaryScreen } from "../screens/SummaryScreen";
import { TimelineScreen } from "../screens/TimelineScreen";
import { TowersScreen } from "../screens/TowersScreen";
import { SectionTabs, Shell } from "./AppShell";
import { CaseProvider, useCaseId } from "./CaseContext";
import { ErrorBoundary } from "./ErrorBoundary";
import { casePath, parseRoute, type CaseView, type Route } from "./routes";

function CaseScreen({ view, fetchImpl }: { view: CaseView; fetchImpl?: FetchLike }) {
  const caseId = useCaseId();
  const props = { caseId, fetchImpl };
  switch (view) {
    case "timeline":
      return <TimelineScreen {...props} />;
    case "movement":
      return <MovementScreen {...props} />;
    case "common-towers":
      return <CommonTowersScreen {...props} />;
    case "co-location":
      return <CoLocationScreen {...props} />;
    case "geo-search":
      return <GeoSearchScreen {...props} />;
    case "anomalies":
      return <AnomaliesScreen {...props} />;
    case "summary":
      return <SummaryScreen {...props} />;
    case "reports":
      return <ReportsScreen {...props} />;
    case "audit":
      return <AuditScreen {...props} />;
    case "custody":
      return <CustodyScreen {...props} />;
    case "evidence":
      return <EvidenceScreen {...props} />;
  }
}

function CaseOverview({ fetchImpl }: { fetchImpl?: FetchLike }) {
  const caseId = useCaseId();
  const tabs: Array<[string, string, string?]> = [
    ["Case overview", casePath(caseId)],
    ["Investigation summary", casePath(caseId, "summary")],
  ];
  return (
    <section className="case-overview screen" data-screen="case-overview">
      <h2>Case workspace – case {caseId}</h2>
      <nav className="case-nav section-tabs workspace-tabs" aria-label="Case workspace">
        <ul>
          {tabs.map(([label, href], i) => (
            <li key={href}>
              <a href={href} aria-current={i === 0 ? "page" : undefined}>
                {label}
              </a>
            </li>
          ))}
        </ul>
      </nav>
      <CaseDashboard fetchImpl={fetchImpl} />
      <ApproximateLocationNotice />
      <IndicatorDisclaimer />
    </section>
  );
}

function View({ route, fetchImpl }: { route: Route; fetchImpl?: FetchLike }) {
  switch (route.kind) {
    case "home":
      return <HomeScreen fetchImpl={fetchImpl} />;
    case "towers":
      return <TowersScreen fetchImpl={fetchImpl} />;
    case "case-overview":
      return (
        <CaseProvider caseId={route.caseId}>
          <CaseOverview fetchImpl={fetchImpl} />
        </CaseProvider>
      );
    case "case-map":
      return (
        <CaseProvider caseId={route.caseId}>
          <SectionTabs caseId={route.caseId} current="map" />
          <LocationMapScreen caseId={route.caseId} fetchImpl={fetchImpl} autoLoad />
        </CaseProvider>
      );
    case "case-view":
      return (
        <CaseProvider caseId={route.caseId}>
          <SectionTabs caseId={route.caseId} current={route.view} />
          <CaseScreen view={route.view} fetchImpl={fetchImpl} />
        </CaseProvider>
      );
    default:
      return (
        <section className="not-found" role="alert">
          Page not found.
        </section>
      );
  }
}

export function App({
  session,
  pathname,
  fetchImpl,
}: {
  session: AuthSession;
  pathname: string;
  fetchImpl?: FetchLike;
}) {
  const route = parseRoute(pathname);
  return (
    <ErrorBoundary>
      <Shell route={route} session={session} banner={<DataModeBanner fetchImpl={fetchImpl} />}>
        <ErrorBoundary>
          <View route={route} fetchImpl={fetchImpl} />
        </ErrorBoundary>
      </Shell>
    </ErrorBoundary>
  );
}
