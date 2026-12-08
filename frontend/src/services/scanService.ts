import api from './api';
import { Scan, Vulnerability } from '../types/scan';
import { PaginatedResponse } from '../types/repository';

export const scanService = {
  getScans: async (repoId: string, signal?: AbortSignal): Promise<PaginatedResponse<Scan>> => {
    const response = await api.get<PaginatedResponse<Scan>>('/reviews/scans/', {
      params: { repository: repoId, _t: Date.now() },
      signal,
    });
    return response.data;
  },

  getScan: async (id: string, signal?: AbortSignal): Promise<Scan> => {
    const response = await api.get<Scan>(`/reviews/scans/${id}/`, {
      params: { _t: Date.now() },
      signal,
    });
    return response.data;
  },

  triggerScan: async (repoId: string, branchName: string = 'main'): Promise<Scan> => {
    const response = await api.post<Scan>('/reviews/scans/', {
      repository: repoId,
      branch_name: branchName,
    });
    return response.data;
  },

  getVulnerabilities: async (
    scanId: string,
    signal?: AbortSignal
  ): Promise<PaginatedResponse<Vulnerability>> => {
    const response = await api.get<PaginatedResponse<Vulnerability>>('/reviews/vulnerabilities/', {
      params: { scan_id: scanId, _t: Date.now() },
      signal,
    });
    return response.data;
  },

  cancelScan: async (scanId: string): Promise<Scan> => {
    const response = await api.post<Scan>(`/reviews/scans/${scanId}/cancel/`);
    return response.data;
  },
};
