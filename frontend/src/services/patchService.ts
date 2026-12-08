import api from './api';
import { Patch } from '../types/scan';
import { PaginatedResponse } from '../types/repository';

export const patchService = {
  getPatches: async (vulnId?: string, scanId?: string): Promise<PaginatedResponse<Patch>> => {
    const params = new URLSearchParams();
    if (vulnId) params.set('vulnerability_id', vulnId);
    if (scanId) params.set('scan_id', scanId);
    params.set('page_size', '200');
    const qs = params.toString();
    const url = qs ? `/patches/?${qs}` : '/patches/';
    const response = await api.get<PaginatedResponse<Patch>>(url);
    return response.data;
  },

  generatePatch: async (vulnId: string, force = false): Promise<Patch> => {
    const response = await api.post<any>('/patches/generate/', {
      vulnerability_id: vulnId,
      force,
    });

    const data = response.data;
    if (data && data.success === false) {
      throw new Error(data.message || data.reason || data.error || 'Patch generation failed.');
    }

    const diffText = (data?.unified_diff || data?.diff_content || '').trim();
    if (!data?.patch_id && !data?.id) {
      throw new Error('Backend returned no persisted patch record.');
    }
    if (!diffText) {
      throw new Error('Backend returned an empty patch diff.');
    }

    if (data.success !== undefined) {
      const valStatus = data.validation?.status;
      const resolvedStatus: Patch['status'] =
        data.status === 'REJECTED' || valStatus === 'FAILED'
          ? 'REJECTED'
          : data.status === 'VERIFIED' || valStatus === 'VERIFIED'
          ? 'VERIFIED'
          : 'GENERATED';

      return {
        id: data.patch_id,
        vulnerability: vulnId,
        suggested_by_agent: data.metadata?.model_id || 'PatchAgent',
        diff_content: data.unified_diff,
        explanation: data.explanation,
        status: resolvedStatus,
        created_at: data.metadata?.generated_at || new Date().toISOString(),
        ai_response_json: {
          summary: data.explanation,
          reasoning: data.reasoning,
          patch: data.patched_code,
          diff: data.unified_diff,
          confidence: data.confidence,
          breaking_change: data.risk_reduction !== 'Low',
          files_modified: [],
          validation: data.validation || {
            semgrep_passed: null,
            bandit_passed: null,
            syntax_passed: null,
            compilation_passed: null,
            status: 'NOT_RUN',
          },
          commit_message: 'Security Fix',
          pr_title: 'AI Generated Security Patch',
          pr_description: data.explanation,
          metadata: data.metadata || {
            status: data.status || 'success',
            source: data.source || 'openrouter',
            provider: data.source || 'openrouter',
            retry_count: data.retry_count || 0,
            model_id: data.metadata?.model_id,
          },
        },
      };
    }

    if (data && !data.id && data.patch_id) {
      return { ...data, id: data.patch_id };
    }
    return data;
  },

  verifyPatch: async (patchId: string): Promise<Patch> => {
    const response = await api.post<Patch>(`/patches/${patchId}/verify/`);
    return response.data;
  },

  createPRPreview: async (patchId: string): Promise<any> => {
    const response = await api.post(`/patches/${patchId}/create_pr_preview/`);
    return response.data;
  }
};
