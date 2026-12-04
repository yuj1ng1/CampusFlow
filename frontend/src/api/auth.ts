import { http } from './http'

export type Role = 'student' | 'teacher_admin'

export interface UserProfile {
  id: number
  username: string
  display_name: string
  role: Role
  student_no: string | null
}

export interface LoginResponse {
  access_token: string
  token_type: 'bearer'
  user: UserProfile
}

export async function login(username: string, password: string): Promise<LoginResponse> {
  return (await http.post<LoginResponse>('/auth/login', { username, password })).data
}

export async function readProfile(): Promise<UserProfile> {
  return (await http.get<UserProfile>('/auth/me')).data
}
