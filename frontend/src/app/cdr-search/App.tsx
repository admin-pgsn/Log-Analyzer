import { Navigate, Route, Routes } from 'react-router'
import Layout from '../../components/cdr-search/Layout'
import { CaseProvider } from '../../state/cdr-search/CaseContext'
import { EvidenceProvider } from '../../state/cdr-search/EvidenceContext'
import Anomalies from '../../pages/cdr-search/Anomalies'
import CallGraph from '../../pages/cdr-search/CallGraph'
import Contacts from '../../pages/cdr-search/Contacts'
import Dashboard from '../../pages/cdr-search/Dashboard'
import DeviceAssociations from '../../pages/cdr-search/DeviceAssociations'
import Frequency from '../../pages/cdr-search/Frequency'
import MergeAnalysis from '../../pages/cdr-search/MergeAnalysis'
import Report from '../../pages/cdr-search/Report'
import Search from '../../pages/cdr-search/Search'

export default function App() {
  return (
    <CaseProvider>
      <EvidenceProvider>
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<Dashboard />} />
            <Route path="search" element={<Search />} />
            {/* Retired duplicate pages: old addresses keep working and lead to the one canonical page */}
            <Route path="records" element={<Navigate to="/search" replace />} />
            <Route path="graph" element={<CallGraph />} />
            <Route path="links" element={<Navigate to="/graph" replace />} />
            <Route path="frequency" element={<Frequency />} />
            <Route path="contacts" element={<Contacts />} />
            <Route path="top-contacts" element={<Navigate to="/contacts" replace />} />
            <Route path="common-contacts" element={<Navigate to="/contacts#common" replace />} />
            <Route path="behaviour" element={<Navigate to="/frequency" replace />} />
            <Route path="devices" element={<DeviceAssociations />} />
            <Route path="merge" element={<MergeAnalysis />} />
            <Route path="report" element={<Report />} />
            <Route path="anomalies" element={<Anomalies />} />
            <Route path="*" element={<p>Page not found.</p>} />
          </Route>
        </Routes>
      </EvidenceProvider>
    </CaseProvider>
  )
}
