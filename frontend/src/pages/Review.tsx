import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useDispatch, useSelector } from 'react-redux';
import { AppDispatch, RootState } from '../store';
import { fetchScanDetail, fetchVulnerabilities, setActiveScanId } from '../store/scanSlice';
import { patchService } from '../services/patchService';
import { Vulnerability, Patch } from '../types/scan';
import { Loader2, AlertCircle } from 'lucide-react';
import { LiveScanProvider } from '../contexts/LiveScanContext';
import { LiveScanDashboard } from './LiveScanDashboard';
import { redactSecrets } from '../utils/redact';
import { isActiveScanStatus, resolveScanViewMode } from '../utils/scanStateMachine';
import { logScanDiagnostic } from '../utils/scanDiagnostics';

// Workspace Components
import { VulnerabilityExplorer } from '../components/workspace/VulnerabilityExplorer';
import { StickyActionBar } from '../components/workspace/StickyActionBar';
import { WorkspaceTabs, TabType } from '../components/workspace/tabs/WorkspaceTabs';
import { VulnerableCodeTab } from '../components/workspace/tabs/VulnerableCodeTab';
import { AIPatchTab } from '../components/workspace/tabs/AIPatchTab';
import { ValidationTab } from '../components/workspace/tabs/ValidationTab';
import { AttackSimulationTab } from '../components/workspace/tabs/AttackSimulationTab';
import { PullRequestTab } from '../components/workspace/tabs/PullRequestTab';

export const ReviewPage = () => {
  const { scanId } = useParams<{ scanId: string }>();
  const dispatch = useDispatch<AppDispatch>();

  const scan = useSelector((state: RootState) => state.scans.activeScan);
  const vulnerabilitiesScanId = useSelector(
    (state: RootState) => state.scans.vulnerabilitiesScanId
  );
  const [isLoading, setIsLoading] = useState(true);

  useEffect(() => {
    if (!scanId) return;
    let cancelled = false;

    dispatch(setActiveScanId(scanId));
    if (scan && scan.id === scanId) {
      setIsLoading(false);
    } else {
      setIsLoading(true);
    }

    Promise.all([
      dispatch(fetchScanDetail(scanId)),
      dispatch(fetchVulnerabilities(scanId)),
    ]).finally(() => {
      if (!cancelled) setIsLoading(false);
    });

    return () => {
      cancelled = true;
    };
  }, [scanId, dispatch]);

  const viewMode = resolveScanViewMode(scan, scanId, vulnerabilitiesScanId);

  useEffect(() => {
    if (!scanId || !scan || scan.id !== scanId) return;
    logScanDiagnostic('review.view_mode_resolved', {
      scan_id: scanId,
      previous_status: scan.status,
      incoming_status: scan.status,
      navigation_decision: viewMode,
    });
  }, [scanId, scan?.status, viewMode]);

  if (
    isLoading &&
    (!scan ||
      scan.id !== scanId ||
      (!isActiveScanStatus(scan.status) && vulnerabilitiesScanId !== scanId))
  ) {
    return (
      <div className="flex justify-center h-screen items-center bg-[#070B16] font-sans">
        <div className="flex flex-col items-center gap-4 text-center">
          <div className="relative">
            <div className="absolute inset-0 bg-[#18E6A8] blur-xl opacity-20 rounded-full" />
            <Loader2 className="h-10 w-10 text-[#18E6A8] animate-spin relative z-10" />
          </div>
          <p className="text-[#94A3B8] text-xs font-mono animate-pulse">
            Initializing Investigation Workspace...
          </p>
        </div>
      </div>
    );
  }

  if (!scan || scan.id !== scanId) {
    return (
      <div className="flex justify-center h-screen items-center bg-[#070B16] font-sans">
        <div className="flex items-center gap-3 text-[#F05B68] bg-[#F05B68]/10 px-5 py-4 rounded-2xl border border-[#F05B68]/20 font-mono text-xs shadow-lg">
          <AlertCircle className="h-5 w-5" />
          <span>Scan record not found or inaccessible</span>
        </div>
      </div>
    );
  }

  if (viewMode === 'live' && scanId) {
    return (
      <LiveScanProvider scanId={scanId}>
        <LiveScanDashboard />
      </LiveScanProvider>
    );
  }

  return <WorkspaceLayout scanId={scanId} />;
};

const WorkspaceLayout = ({ scanId }: { scanId: string }) => {
  const dispatch = useDispatch<AppDispatch>();
  const scan = useSelector((state: RootState) => state.scans.activeScan);
  const vulnerabilities = useSelector((state: RootState) => state.scans.vulnerabilities);
  const vulnerabilitiesScanId = useSelector(
    (state: RootState) => state.scans.vulnerabilitiesScanId
  );

  const [selectedVuln, setSelectedVuln] = useState<Vulnerability | null>(null);
  const [patches, setPatches] = useState<Record<string, Patch>>({});
  const [activeTab, setActiveTab] = useState<TabType>('code');

  const [isGeneratingPatch, setIsGeneratingPatch] = useState(false);
  const [generationError, setGenerationError] = useState<any | null>(null);
  const [isVerifyingPatch, setIsVerifyingPatch] = useState(false);

  // PR generation state
  const [isCreatingPR, setIsCreatingPR] = useState(false);
  const [prError, setPrError] = useState<any | null>(null);

  // Reset selected vulnerability and patches cleanly when switching scans
  useEffect(() => {
    setSelectedVuln(null);
    setPatches({});
    setActiveTab('code');
    setGenerationError(null);
    setPrError(null);
  }, [scanId]);

  useEffect(() => {
    if (vulnerabilitiesScanId === scanId && vulnerabilities.length > 0) {
      setSelectedVuln((prev) => {
        if (prev && vulnerabilities.some((v) => v.id === prev.id)) {
          return prev;
        }
        try {
          const savedId = window.sessionStorage.getItem(`securecode.selectedVuln.${scanId}`);
          if (savedId) {
            const matched = vulnerabilities.find((v) => v.id === savedId);
            if (matched) return matched;
          }
        } catch {
          // ignore storage unavailability
        }
        return vulnerabilities[0];
      });
    }
  }, [scanId, vulnerabilitiesScanId, vulnerabilities]);

  useEffect(() => {
    if (!scanId || !selectedVuln?.id) return;
    try {
      window.sessionStorage.setItem(`securecode.selectedVuln.${scanId}`, selectedVuln.id);
    } catch {
      // ignore storage unavailability
    }
  }, [scanId, selectedVuln?.id]);

  useEffect(() => {
    let cancelled = false;
    if (
      scan &&
      scan.id === scanId &&
      (scan.status === 'COMPLETED' ||
        scan.status === 'PARTIAL_SUCCESS' ||
        scan.status === 'FAILED' ||
        scan.status === 'CANCELLED')
    ) {
      if (vulnerabilitiesScanId !== scanId) {
        dispatch(fetchVulnerabilities(scanId));
      }
      patchService.getPatches(undefined, scanId).then((patchesData) => {
        if (cancelled) return;
        const patchesMap: Record<string, Patch> = {};
        patchesData.results.forEach((p) => {
          patchesMap[p.vulnerability] = p;
        });
        setPatches(patchesMap);
      }).catch(() => {});
    }
    return () => {
      cancelled = true;
    };
  }, [scanId, scan?.status, vulnerabilitiesScanId, dispatch]);

  if (!scan) return null;

  const repoId = scan.repository || 'unknown';
  const patch = selectedVuln ? patches[selectedVuln.id] : null;
  const prData = patch?.pr_preview_data || (patch?.status === 'PR_PREVIEW' && patch?.ai_response_json);

  // Clear stale patch/PR errors when switching vulnerabilities
  useEffect(() => {
    setGenerationError(null);
    setPrError(null);
  }, [selectedVuln?.id]);

  const handleGeneratePatch = async (force = false) => {
    if (!selectedVuln || isGeneratingPatch) return;
    setIsGeneratingPatch(true);
    setGenerationError(null);
    setPrError(null);
    setActiveTab('patch');

    try {
      const generatedPatch = await patchService.generatePatch(selectedVuln.id, force);
      setPatches((prev) => ({
        ...prev,
        [selectedVuln.id]: generatedPatch,
      }));
    } catch (err: any) {
      setGenerationError(
        err.response?.data || err.message || 'Network error while generating patch'
      );
    } finally {
      setIsGeneratingPatch(false);
    }
  };

  const handleVerifyPatch = async () => {
    if (!patch || !patch.id || isVerifyingPatch) return;
    setIsVerifyingPatch(true);
    try {
      const updatedPatch = await patchService.verifyPatch(patch.id);
      setPatches((prev) => ({
        ...prev,
        [updatedPatch.vulnerability]: updatedPatch,
      }));
    } catch (err: any) {
      setGenerationError(
        err.response?.data || err.message || 'Failed to execute patch validation'
      );
    } finally {
      setIsVerifyingPatch(false);
    }
  };

  const handleCreatePR = async () => {
    if (!patch || !patch.id || isCreatingPR) return;
    setIsCreatingPR(true);
    setPrError(null);
    try {
      const previewData = await patchService.createPRPreview(patch.id);
      setPatches((prev) => ({
        ...prev,
        [patch.vulnerability]: {
          ...patch,
          status: 'PR_OPENED',
          pr_preview_data: previewData,
          pr_url: previewData.pr_url,
          pr_number: previewData.pr_number,
        },
      }));
      setIsCreatingPR(false);
      setActiveTab('pr');
    } catch (err: any) {
      setIsCreatingPR(false);
      setPrError(err.response?.data || err.message || 'Failed to create Pull Request');
    }
  };

  const hasValidPatchDiff = Boolean(
    patch &&
      patch.status !== 'REJECTED' &&
      (patch.diff_content || '').trim().length > 0 &&
      !String(patch.id).startsWith('fallback-')
  );

  return (
    <div className="flex flex-col h-[calc(100vh-4rem)] max-h-[calc(100vh-4rem)] bg-[#070B16] text-[#F8FAFC] font-sans overflow-hidden antialiased">
      <StickyActionBar
        scanId={scanId}
        repoId={repoId}
        hasPatch={hasValidPatchDiff}
        isGeneratingPatch={isGeneratingPatch}
        onGeneratePatch={() => handleGeneratePatch(false)}
      />

      {scan.status === 'FAILED' && (
        <div className="px-6 py-3 bg-[#F05B68]/10 border-b border-[#F05B68]/30 flex items-center gap-3 text-xs font-mono text-[#F05B68]">
          <AlertCircle className="h-4 w-4 flex-shrink-0" />
          <span>
            <strong>Scan Failed:</strong> {redactSecrets(scan.error_message) || 'AI analysis failed before completion.'}
          </span>
        </div>
      )}

      {scan.status === 'PARTIAL_SUCCESS' && (
        <div className="px-6 py-3 bg-[#FBBF24]/10 border-b border-[#FBBF24]/30 flex items-center gap-3 text-xs font-mono text-[#FBBF24]">
          <AlertCircle className="h-4 w-4 flex-shrink-0" />
          <span>
            <strong>Partial Success (Static Findings Preserved):</strong>{' '}
            {redactSecrets(scan.error_message || scan.ai_error) || 'AI analysis was degraded; deterministic static findings remain available below.'}
          </span>
        </div>
      )}

      {scan.status === 'CANCELLED' && (
        <div className="px-6 py-3 bg-slate-800/80 border-b border-white/10 flex items-center gap-3 text-xs font-mono text-[#94A3B8]">
          <AlertCircle className="h-4 w-4 flex-shrink-0" />
          <span>
            <strong>Scan Cancelled:</strong> {redactSecrets(scan.error_message) || 'Execution was cancelled; partial findings are shown below.'}
          </span>
        </div>
      )}

      <div className="flex flex-1 min-h-0 overflow-hidden">
        {/* LEFT PANEL - Vulnerability Explorer */}
        <div className="w-[320px] lg:w-[400px] shrink-0 border-r border-white/[0.08] flex flex-col z-20 bg-[#111827]">
              <VulnerabilityExplorer
                vulnerabilities={vulnerabilities}
                patches={patches}
                selectedVulnId={selectedVuln?.id || null}
                onSelect={(vuln) => {
                  setSelectedVuln(vuln);
                  setActiveTab('code');
                  setGenerationError(null);
                  setPrError(null);
                }}
              />
        </div>

        {/* RIGHT PANEL - Investigation Workspace */}
        <div className="flex-1 flex flex-col min-w-0 bg-[#070B16] relative">
          {selectedVuln ? (
            <>
              <WorkspaceTabs
                activeTab={activeTab}
                onTabChange={setActiveTab}
                hasPatch={!!patch}
                hasPR={!!prData}
              />

              <div className="flex-1 overflow-y-auto p-6 custom-scrollbar">
                {activeTab === 'code' && <VulnerableCodeTab vuln={selectedVuln} />}
                {activeTab === 'patch' && (
                  <AIPatchTab
                    patch={patch}
                    isGenerating={isGeneratingPatch}
                    onGenerate={() => handleGeneratePatch(false)}
                    onRegenerate={() => handleGeneratePatch(true)}
                    error={generationError}
                    prError={prError}
                    onClearPrError={() => setPrError(null)}
                    isCreatingPR={isCreatingPR}
                    onCreatePR={handleCreatePR}
                  />
                )}
                {activeTab === 'validation' && patch && (
                  <ValidationTab
                    vuln={selectedVuln}
                    patch={patch}
                    isVerifying={isVerifyingPatch}
                    onVerify={handleVerifyPatch}
                  />
                )}
                {activeTab === 'simulation' && <AttackSimulationTab vuln={selectedVuln} patch={patch} />}
                {activeTab === 'pr' && prData && <PullRequestTab prData={prData} />}
              </div>
            </>
          ) : (
            <div className="flex-1 flex items-center justify-center">
              <div className="text-center text-[#94A3B8] font-sans max-w-md px-6">
                <AlertCircle className={`h-12 w-12 mx-auto mb-4 ${scan.status === 'FAILED' ? 'text-[#F05B68]' : 'text-[#18E6A8] opacity-50'}`} />
                <p className="font-bold text-[#F8FAFC]">
                  {scan.status === 'FAILED' ? 'Security Scan Failed' : 'No vulnerability selected'}
                </p>
                <p className="text-xs mt-1 text-[#94A3B8] font-mono">
                  {scan.status === 'FAILED'
                    ? (redactSecrets(scan.error_message) || 'AI analysis failed during execution. Check worker logs and retry.')
                    : 'Select an item from the explorer to begin investigation.'}
                </p>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
