import { BrowserRouter, Route, Routes } from "react-router-dom";
import { RequireAuth } from "./components/layout/AppLayout";
import { AuthProvider } from "./context/AuthContext";
import ChatPage from "./pages/ChatPage";
import DashboardPage from "./pages/DashboardPage";
import DocumentDetailsPage from "./pages/DocumentDetailsPage";
import DocumentsPage from "./pages/DocumentsPage";
import IngestionPage from "./pages/IngestionPage";
import LoginPage from "./pages/LoginPage";
import SearchPage from "./pages/SearchPage";
import SettingsPage from "./pages/SettingsPage";
import TerminologyPage from "./pages/TerminologyPage";
import ViewerPage from "./pages/ViewerPage";

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route element={<RequireAuth />}>
            <Route path="/" element={<DashboardPage />} />
            <Route path="/search" element={<SearchPage />} />
            <Route path="/documents" element={<DocumentsPage />} />
            <Route path="/documents/:id" element={<DocumentDetailsPage />} />
            <Route path="/viewer/:id" element={<ViewerPage />} />
            <Route path="/chat" element={<ChatPage />} />
            <Route path="/ingestion" element={<IngestionPage />} />
            <Route path="/terminology" element={<TerminologyPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="*" element={<DashboardPage />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  );
}
