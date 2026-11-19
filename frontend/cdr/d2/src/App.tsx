import { Navigate, Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import { CaseProvider } from './context/CaseContext'
import { EvidenceProvider } from './context/EvidenceContext'
import Anomalies from './pages/Anomalies'
import CallGraph from './pages/CallGraph'
import Contacts from './pages/Contacts'
import Dashboard from './pages/Dashboard'
import DeviceAssociations from './pages/DeviceAssociations'
import Frequency from './pages/Frequency'
import MergeAnalysis from './pages/MergeAnalysis'
import Report from './pages/Report'
import Search from './pages/Search'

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
