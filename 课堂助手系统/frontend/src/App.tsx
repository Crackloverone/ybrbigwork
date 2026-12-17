import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { LoginPage } from './pages/LoginPage';
import { PortalPage } from './pages/PortalPage';
import { AdminPage } from './pages/AdminPage';
import { ClassDetailPage } from './pages/ClassDetailPage';
import { ClassroomPage } from './pages/ClassroomPage';
import { ContentPage } from './pages/ContentPage';
import { VoiceprintPage } from './pages/VoiceprintPage';
import { getUser } from './lib/api';

function HomeRedirect() {
  const u = getUser();
  if (!u) return <Navigate to="/login" replace />;
  return <Navigate to={u.role === 'admin' ? '/admin' : '/portal'} replace />;
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<HomeRedirect />} />
        <Route path="/login" element={<LoginPage />} />
        <Route path="/portal" element={<PortalPage />} />
        <Route path="/voiceprint" element={<VoiceprintPage />} />
        <Route path="/admin" element={<AdminPage />} />
        <Route path="/classes/:classId" element={<ClassDetailPage />} />
        <Route path="/classroom/:code" element={<ClassroomPage />} />
        <Route path="/sessions/:code/content" element={<ContentPage />} />
        <Route path="*" element={<HomeRedirect />} />
      </Routes>
    </BrowserRouter>
  );
}
