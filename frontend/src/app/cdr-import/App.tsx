import { Navigate, Route, Routes } from "react-router";

import { AppLayout } from "../../layouts/cdr-import/AppLayout";
import { FieldMappingPage } from "../../pages/cdr-import/FieldMappingPage";
import { ImportDetailsPage } from "../../pages/cdr-import/ImportDetailsPage";
import { ImportHistoryPage } from "../../pages/cdr-import/ImportHistoryPage";
import { ImportProgressPage } from "../../pages/cdr-import/ImportProgressPage";
import { ImportWizardPage } from "../../pages/cdr-import/ImportWizardPage";
import { LatestImportRedirect } from "../../pages/cdr-import/LatestImportRedirect";
import { UploadPage } from "../../pages/cdr-import/UploadPage";
import { ValidationErrorsPage } from "../../pages/cdr-import/ValidationErrorsPage";
import { AppStateProvider } from "../../state/cdr-import/AppState";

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
