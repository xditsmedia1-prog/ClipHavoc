import { Word, StyleConfig, TextStyle } from '../../types';

export interface CaptionPluginProps {
  words: Word[];
  currentTime: number;
  fps: number;
  captionX?: number;
  captionY?: number;
  maxWidth?: number;
  textStyle?: TextStyle;
  styleConfig?: StyleConfig;
  alphaSlotReveal?: boolean;
}
