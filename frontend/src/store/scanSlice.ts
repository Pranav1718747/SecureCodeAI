/** Redux slice tracking canonical active security scan jobs, findings isolation, and filters. */

import { createSlice, createAsyncThunk, PayloadAction } from '@reduxjs/toolkit';
import { Scan, Vulnerability } from '../types/scan';
import { scanService } from '../services/scanService';
import { filterFindingsForScan, reconcileScanState } from '../utils/scanStateMachine';
import { logScanDiagnostic } from '../utils/scanDiagnostics';

const ACTIVE_SCAN_STORAGE_KEY = 'scai_last_active_scan_id';

const persistActiveScanId = (scanId: string | null) => {
  try {
    if (scanId) {
      sessionStorage.setItem(ACTIVE_SCAN_STORAGE_KEY, scanId);
    } else {
      sessionStorage.removeItem(ACTIVE_SCAN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors in restricted contexts.
  }
};

interface ScanFilters {
  severity: string | null;
  search: string;
}

interface ScanState {
  scans: Scan[];
  activeScanId: string | null;
  activeScan: Scan | null;
  vulnerabilitiesScanId: string | null;
  vulnerabilities: Vulnerability[];
  filters: ScanFilters;
  loading: boolean;
  scanning: boolean;
  error: string | null;
}

const initialState: ScanState = {
  scans: [],
  activeScanId: null,
  activeScan: null,
  vulnerabilitiesScanId: null,
  vulnerabilities: [],
  filters: { severity: null, search: '' },
  loading: false,
  scanning: false,
  error: null,
};

export const fetchScans = createAsyncThunk(
  'scans/fetchAll',
  async (repositoryId: string, { rejectWithValue }) => {
    try {
      const data = await scanService.getScans(repositoryId);
      return data.results;
    } catch (err: unknown) {
      const error = err as { response?: { data?: { detail?: string } } };
      return rejectWithValue(error.response?.data?.detail || 'Failed to load scans');
    }
  }
);

export const createScan = createAsyncThunk(
  'scans/create',
  async ({ repositoryId, branch }: { repositoryId: string; branch: string }, { rejectWithValue }) => {
    try {
      return await scanService.triggerScan(repositoryId, branch);
    } catch (err: unknown) {
      const error = err as { response?: { data?: { detail?: string } } };
      return rejectWithValue(error.response?.data?.detail || 'Failed to start scan');
    }
  }
);

export const fetchScanDetail = createAsyncThunk(
  'scans/fetchDetail',
  async (scanId: string, { rejectWithValue }) => {
    try {
      return await scanService.getScan(scanId);
    } catch (err: unknown) {
      const error = err as { response?: { data?: { detail?: string } } };
      return rejectWithValue(error.response?.data?.detail || 'Failed to load scan');
    }
  }
);

export const fetchVulnerabilities = createAsyncThunk<
  { scanId: string; results: Vulnerability[] },
  string
>(
  'scans/fetchVulnerabilities',
  async (scanId: string, { rejectWithValue }) => {
    try {
      const data = await scanService.getVulnerabilities(scanId);
      return { scanId, results: filterFindingsForScan(data.results, scanId) };
    } catch (err: unknown) {
      const error = err as { response?: { data?: { detail?: string } } };
      return rejectWithValue(error.response?.data?.detail || 'Failed to load vulnerabilities');
    }
  }
);

const scanSlice = createSlice({
  name: 'scans',
  initialState,
  reducers: {
    setActiveScanId(state, action: PayloadAction<string | null>) {
      const nextId = action.payload;
      if (state.activeScanId !== nextId) {
        state.activeScanId = nextId;
        persistActiveScanId(nextId);
        if (state.activeScan && state.activeScan.id !== nextId) {
          state.activeScan = null;
        }
        if (state.vulnerabilitiesScanId !== nextId) {
          state.vulnerabilitiesScanId = null;
          state.vulnerabilities = [];
        }
      }
    },
    setActiveScan(state, action: PayloadAction<Scan | null>) {
      const incoming = action.payload;
      state.activeScanId = incoming?.id || null;
      persistActiveScanId(state.activeScanId);
      state.activeScan = incoming;
      if (incoming && state.vulnerabilitiesScanId !== incoming.id) {
        state.vulnerabilitiesScanId = null;
        state.vulnerabilities = [];
      }
    },
    setFilters(state, action: PayloadAction<Partial<ScanFilters>>) {
      state.filters = { ...state.filters, ...action.payload };
    },
    clearScans(state) {
      state.scans = [];
      state.activeScanId = null;
      state.activeScan = null;
      state.vulnerabilitiesScanId = null;
      state.vulnerabilities = [];
      persistActiveScanId(null);
    },
    appendVulnerabilities(
      state,
      action: PayloadAction<{ scanId?: string; items: Vulnerability[] } | Vulnerability[]>
    ) {
      const items = Array.isArray(action.payload) ? action.payload : action.payload.items;
      const targetScanId = Array.isArray(action.payload)
        ? state.activeScanId
        : action.payload.scanId || state.activeScanId;

      if (!targetScanId) return;
      const scoped = filterFindingsForScan(items, targetScanId);
      const existingIds = new Set(state.vulnerabilities.map((v) => v.id));
      const newVulns = scoped.filter((v) => !existingIds.has(v.id));
      if (newVulns.length > 0) {
        state.vulnerabilities = [...state.vulnerabilities, ...newVulns];
      }
    },
    updateActiveScan(state, action: PayloadAction<Partial<Scan>>) {
      const incoming = action.payload;
      const targetId = incoming.id || state.activeScanId || undefined;
      if (state.activeScanId && targetId && targetId !== state.activeScanId) {
        logScanDiagnostic('redux.updateActiveScan.ignored_cross_scan', {
          scan_id: targetId,
          previous_status: state.activeScan?.status,
          incoming_status: incoming.status,
        });
        return;
      }

      const nextActive = reconcileScanState(state.activeScan, incoming, state.activeScanId || undefined);
      if (nextActive) {
        state.activeScan = nextActive;
        state.activeScanId = nextActive.id;
      }

      if (incoming.id) {
        const index = state.scans.findIndex((s) => s.id === incoming.id);
        if (index !== -1) {
          state.scans[index] = reconcileScanState(state.scans[index], incoming, incoming.id) || state.scans[index];
        }
      }
    },
  },
  extraReducers: (builder) => {
    builder
      .addCase(fetchScans.pending, (state) => {
        state.loading = true;
        state.error = null;
      })
      .addCase(fetchScans.fulfilled, (state, action) => {
        state.loading = false;
        state.scans = action.payload;
      })
      .addCase(fetchScans.rejected, (state, action) => {
        state.loading = false;
        state.error = action.payload as string;
      })
      .addCase(createScan.pending, (state) => {
        state.scanning = true;
      })
      .addCase(createScan.fulfilled, (state, action) => {
        state.scanning = false;
        state.scans.unshift(action.payload);
        state.activeScanId = action.payload.id;
        state.activeScan = action.payload;
        state.vulnerabilitiesScanId = null;
        state.vulnerabilities = [];
        persistActiveScanId(action.payload.id);
      })
      .addCase(createScan.rejected, (state) => {
        state.scanning = false;
      })
      .addCase(fetchScanDetail.fulfilled, (state, action) => {
        const incoming = action.payload;
        if (state.activeScanId && incoming.id !== state.activeScanId) {
          logScanDiagnostic('redux.fetchScanDetail.ignored_stale_route', {
            scan_id: incoming.id,
            incoming_status: incoming.status,
            detail: `Expected ${state.activeScanId}`,
          });
          return;
        }
        state.activeScanId = incoming.id;
        persistActiveScanId(incoming.id);
        state.activeScan = reconcileScanState(state.activeScan, incoming, incoming.id) || incoming;
      })
      .addCase(fetchVulnerabilities.fulfilled, (state, action) => {
        const { scanId, results } = action.payload;
        if (state.activeScanId && scanId !== state.activeScanId) {
          return;
        }
        state.vulnerabilitiesScanId = scanId;
        state.vulnerabilities = results;
      });
  },
});

export const {
  setActiveScanId,
  setActiveScan,
  setFilters,
  clearScans,
  appendVulnerabilities,
  updateActiveScan,
} = scanSlice.actions;
export default scanSlice.reducer;
