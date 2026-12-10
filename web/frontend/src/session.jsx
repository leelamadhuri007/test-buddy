// Who is logged in, their role and projects, shared with every page.
import { createContext, useContext } from 'react'

export const Session = createContext({ user: null, projects: [], project: null })
export const useSession = () => useContext(Session)

const RANK = { viewer: 0, tester: 1, admin: 2 }
export const can = (user, role) => !!user && RANK[user.role] >= RANK[role]
