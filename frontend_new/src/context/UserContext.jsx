import { createContext, useContext, useEffect, useState } from 'react'
import { loginUser, registerUser } from '../services/api'

const STORAGE_KEY = 'vidhanai-user'

const UserContext = createContext(null)

// Portal profile: sign up / sign in against the VidhanAI backend and remember
// the session in localStorage (demo-grade — no tokens). The stored email is the
// single source of truth for alert subscriptions, so users never retype it.
export function UserProvider({ children }) {
  const [user, setUser] = useState(null)
  const [ready, setReady] = useState(false)

  useEffect(() => {
    let stored = null
    try {
      const raw = localStorage.getItem(STORAGE_KEY)
      if (raw) stored = JSON.parse(raw)
    } catch {
      /* localStorage unavailable — start signed out */
    }
    setUser(stored)
    setReady(true)

    const onExpired = () => {
      setUser(null)
    }
    window.addEventListener('vidhanai:session-expired', onExpired)
    return () => window.removeEventListener('vidhanai:session-expired', onExpired)
  }, [])

  const persist = (next) => {
    setUser(next)
    try {
      if (next) localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
      else localStorage.removeItem(STORAGE_KEY)
    } catch {
      /* ignore storage errors */
    }
  }

  const signIn = async (email, password) => {
    const data = await loginUser({ email, password })
    const account = data?.user ? { ...data.user, token: data.token || null } : null
    if (!data?.success || !account) throw new Error(data?.error || 'Sign in failed')
    persist(account)
    return account
  }

  const signUp = async ({ email, username, password }) => {
    const data = await registerUser({ email, username, password })
    const account = data?.user ? { ...data.user, token: data.token || null } : null
    if (!data?.success || !account) throw new Error(data?.error || 'Sign up failed')
    persist(account)
    return account
  }

  const signOut = () => persist(null)

  const updateAccount = (partialUser) => {
    if (!user) return
    persist({ ...user, ...partialUser, token: user.token })
  }

  return (
    <UserContext.Provider value={{ user, ready, signIn, signUp, signOut, updateAccount }}>
      {children}
    </UserContext.Provider>
  )
}

export function useUser() {
  const ctx = useContext(UserContext)
  if (!ctx) throw new Error('useUser must be used inside a <UserProvider>')
  return ctx
}
