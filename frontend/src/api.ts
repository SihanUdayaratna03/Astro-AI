// In production the site and the API share one address (CloudFront), so a relative
// path is all that is needed. `npm run dev` forwards /api to the local backend.
export const API: string = import.meta.env.VITE_API_BASE ?? '/api';
