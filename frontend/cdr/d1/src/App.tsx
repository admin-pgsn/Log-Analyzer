import { Navigate, Route, Routes } from "react-router-dom";

import { AppLayout } from "./layout/AppLayout";
import { FieldMappingPage } from "./pages/FieldMappingPage";
import { ImportDetailsPage } from "./pages/ImportDetailsPage";
import { ImportHistoryPage } from "./pages/ImportHistoryPage";
import { ImportProgressPage } from "./pages/ImportProgressPage";
import { ImportWizardPage } from "./pages/ImportWizardPage";
import { LatestImportRedirect } from "./pages/LatestImportRedirect";
import { UploadPage } from "./pages/UploadPage";
import { ValidationErrorsPage } from "./pages/ValidationErrorsPage";
import { AppStateProvider } from "./state/AppState";

export function AppRoutes() {
  return (
    <Routes>
      <Route element={<AppLayout />}>
        <Route index element={<Navigate to="/upload" replace />} />
        <Route path="upload" element={<UploadPage />} />
        <Route path="import/settings" element={<ImportWizardPage />} />
        <Route path="import/mapping" element={<FieldMappingPage />} />
        <Route path="imports" element={<ImportHistoryPage />} />
        <Route path="imports/latest/:view" element={<LatestImportRedirect />} />
        <Route path="imports/:importId" element={<ImportDetailsPage />} />
        <Route path="imports/:importId/progress" element={<ImportProgressPage />} />
        <Route path="imports/:importId/errors" element={<ValidationErrorsPage />} />
        <Route path="imports/:importId/remap" element={<FieldMappingPage retry />} />
        <Route path="*" element={<div className="empty">Page not found.</div>} />
      </Route>
    </Routes>
  );
}

export function App() {
  return (
    <AppStateProvider>
      <AppRoutes />
    </AppStateProvider>
  );
}
