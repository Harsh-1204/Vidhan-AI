import { lazy, Suspense } from 'react'
import { Routes, Route } from 'react-router-dom'
import Sidebar from './components/Sidebar'
import LandingPage from './pages/LandingPage'
import { UserProvider } from './context/UserContext'

const ExplorePage = lazy(() => import('./pages/ExplorePage'))
const ResearchPage = lazy(() => import('./pages/ResearchPage'))
const SummarizerPage = lazy(() => import('./pages/SummarizerPage'))
const AmendmentsPage = lazy(() => import('./pages/AmendmentsPage'))
const AlertsPage = lazy(() => import('./pages/AlertsPage'))
const FavoritesPage = lazy(() => import('./pages/FavoritesPage'))
const AnalyticsPage = lazy(() => import('./pages/AnalyticsPage'))
const ProfilePage = lazy(() => import('./pages/ProfilePage'))
const AdminPage = lazy(() => import('./pages/AdminPage'))

function PageFallback() {
  return (
    <div className="container" style={{ padding: '3rem 1.25rem', textAlign: 'center', color: 'var(--text-3)' }}>
      Loading view…
    </div>
  )
}

// App shell: main.jsx provides <BrowserRouter>. Layout mirrors the CRM SaaS
// reference — floating sidebar + lazy-loaded content routes.
export default function App() {
  return (
    <UserProvider>
    <div style={{ minHeight: '100vh', background: 'var(--bg)', color: 'var(--text-1)' }}>
      <Sidebar />
      <div className="app-main">
        <main style={{ flex: 1 }}>
          <Suspense fallback={<PageFallback />}>
            <Routes>
              <Route path="/" element={<LandingPage />} />
              <Route path="/explore" element={<ExplorePage />} />
              <Route path="/research" element={<ResearchPage />} />
              <Route path="/summarize" element={<SummarizerPage />} />
              <Route path="/amendments" element={<AmendmentsPage />} />
              <Route path="/alerts" element={<AlertsPage />} />
              <Route path="/favorites" element={<FavoritesPage />} />
              <Route path="/analytics" element={<AnalyticsPage />} />
              <Route path="/profile" element={<ProfilePage />} />
              <Route path="/admin" element={<AdminPage />} />
              <Route
                path="*"
                element={
                  <div className="container" style={{ padding: '4rem 1rem', textAlign: 'center' }}>
                    <div style={{ fontSize: '3rem', marginBottom: '0.75rem' }}>🔍</div>
                    <h1 className="page-title" style={{ marginBottom: '0.5rem' }}>Page not found</h1>
                    <p className="page-sub" style={{ marginBottom: '1.25rem' }}>
                      The page you are looking for does not exist.
                    </p>
                    <a href="/" className="btn btn-primary">Back to Home</a>
                  </div>
                }
              />
            </Routes>
          </Suspense>
        </main>
        <footer className="container" style={{ padding: '1.5rem 1.25rem', borderTop: '1px solid var(--border)', marginTop: '2rem' }}>
          <div className="flex flex-col sm:flex-row items-center justify-between gap-2">
            <p className="text-xs" style={{ color: 'var(--text-3)', margin: 0 }}>
              © {new Date().getFullYear()} VidhanAI · Generative AI Legislative Simplification Engine
            </p>
            <p className="text-xs" style={{ color: 'var(--text-3)', margin: 0 }}>
              Data from PRS Legislative Research &amp; Sansad
            </p>
          </div>
        </footer>
      </div>
    </div>
    </UserProvider>
  )
}
