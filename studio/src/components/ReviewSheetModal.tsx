import React from 'react';
import { X, RefreshCw, Download, ExternalLink } from 'lucide-react';

interface ReviewSheetModalProps {
  isOpen: boolean;
  onClose: () => void;
  sheetUrl: string | null;
  projectId: string;
  onRegenerateSheet: () => void;
  isRegenerating: boolean;
}

export const ReviewSheetModal: React.FC<ReviewSheetModalProps> = ({
  isOpen,
  onClose,
  sheetUrl,
  projectId,
  onRegenerateSheet,
  isRegenerating,
}) => {
  if (!isOpen) return null;

  return (
    <div className="fixed inset-0 z-50 bg-[#000000]/80 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="bg-[#111113] border border-[rgba(255,255,255,0.12)] rounded-xl w-full max-w-5xl shadow-2xl flex flex-col overflow-hidden max-h-[90vh]">
        {/* Header */}
        <div className="px-4 py-3 border-b border-[rgba(255,255,255,0.08)] flex items-center justify-between bg-[#141416]">
          <div className="flex items-center gap-2">
            <span className="font-mono text-xs font-bold text-[#F59E0B]">
              5-PANEL SAFE-ZONE REVIEW SHEET
            </span>
            <span className="text-xs text-[#8E8E93]">({projectId})</span>
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={onRegenerateSheet}
              disabled={isRegenerating}
              className="flex items-center gap-1.5 px-2.5 py-1 text-xs font-semibold bg-[#18181B] hover:bg-[#202024] text-[#F4F4F5] rounded border border-[rgba(255,255,255,0.08)] transition-colors disabled:opacity-40"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${isRegenerating ? 'animate-spin text-[#F59E0B]' : ''}`} />
              <span>{isRegenerating ? 'Rendering Sheet...' : 'Regenerate'}</span>
            </button>

            {sheetUrl && (
              <a
                href={sheetUrl}
                download={`${projectId}_sheet.jpg`}
                target="_blank"
                rel="noreferrer"
                className="p-1 text-[#8E8E93] hover:text-[#F4F4F5] transition-colors"
                title="Download / Open full resolution"
              >
                <ExternalLink className="w-4 h-4" />
              </a>
            )}

            <button
              onClick={onClose}
              className="p-1 text-[#8E8E93] hover:text-[#F4F4F5] transition-colors ml-2"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>

        {/* Content Preview */}
        <div className="flex-1 overflow-auto p-4 flex items-center justify-center bg-[#09090B]">
          {sheetUrl ? (
            <img
              src={sheetUrl}
              alt="Review Sheet"
              className="max-w-full max-h-[70vh] rounded-lg border border-[rgba(255,255,255,0.08)] shadow-lg object-contain"
            />
          ) : (
            <div className="text-center py-12 text-[#8E8E93] space-y-2">
              <div className="text-sm font-semibold text-[#F4F4F5]">No Review Sheet Generated Yet</div>
              <div className="text-xs text-[#52525B]">
                Click "Regenerate" to render a fast 5-panel safe-zone contact sheet.
              </div>
            </div>
          )}
        </div>

        {/* Footer Info */}
        <div className="px-4 py-2 border-t border-[rgba(255,255,255,0.08)] bg-[#141416] flex items-center justify-between text-[11px] font-mono text-[#8E8E93]">
          <div className="flex items-center gap-4">
            <span className="flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-[#00F0FF]" /> Cyan: 792x960 Safe Content
            </span>
            <span className="flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-[#EF4444]" /> Red: Platform UI Exclusions
            </span>
            <span className="flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-[#F59E0B]" /> Yellow: Right Action Rail
            </span>
          </div>
          <div>5 Samples: Hook, Setup, Conflict, Climax, Outro</div>
        </div>
      </div>
    </div>
  );
};
