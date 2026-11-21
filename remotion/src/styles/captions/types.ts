import { Word, StyleConfig } from '../../types';

export interface CaptionPluginProps {
  words: Word[];
  currentTime: number;
  fps: number;
  captionY: number;
  styleConfig?: StyleConfig;
  alphaSlotReveal?: boolean;
}
