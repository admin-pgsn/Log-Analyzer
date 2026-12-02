import type { FetchLike } from "../../api/cdr-location/client";
import type { AuthSession } from "../../auth/cdr-location/session";
import { DataModeBanner } from "../../components/cdr-location/DataModeBanner";
import { ApproximateLocationNotice, IndicatorDisclaimer } from "../../components/cdr-location/Notices";
import { AnomaliesScreen } from "../../pages/cdr-location/AnomaliesScreen";
import { AuditScreen } from "../../pages/cdr-location/AuditScreen";
import { CaseDashboard } from "../../pages/cdr-location/CaseDashboard";
import { CoLocationScreen } from "../../pages/cdr-location/CoLocationScreen";
import { CommonTowersScreen } from "../../pages/cdr-location/CommonTowersScreen";
import { CustodyScreen } from "../../pages/cdr-location/CustodyScreen";
import { EvidenceScreen } from "../../pages/cdr-location/EvidenceScreen";
import { HomeScreen } from "../../pages/cdr-location/HomeScreen";
import { GeoSearchScreen } from "../../pages/cdr-location/GeoSearchScreen";
import { LocationMapScreen } from "../../pages/cdr-location/LocationMapScreen";
import { MovementScreen } from "../../pages/cdr-location/MovementScreen";
import { ReportsScreen } from "../../pages/cdr-location/ReportsScreen";
import { SummaryScreen } from "../../pages/cdr-location/SummaryScreen";
import { TimelineScreen } from "../../pages/cdr-location/TimelineScreen";
import { TowersScreen } from "../../pages/cdr-location/TowersScreen";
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
