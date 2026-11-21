import { loadFont } from '@remotion/fonts';
import { loadFont as loadGoogleInter } from '@remotion/google-fonts/Inter';
import { staticFile } from 'remotion';

let fontsLoaded = false;

/**
 * Singleton font loader using @remotion/fonts + staticFile() with delayRender/continueRender safety.
 * Bundles Montserrat and Inter to guarantee zero font-popping mid-render.
 */
export const loadFonts = (): void => {
  if (fontsLoaded) {
    return;
  }
  fontsLoaded = true;

  try {
    loadFont({
      family: 'Montserrat',
      url: staticFile('fonts/Montserrat-ExtraBold.ttf'),
      weight: '900',
    });
  } catch (e) {
    console.warn('[loadFonts] Failed to load local Montserrat-ExtraBold:', e);
  }

  try {
    loadFont({
      family: 'Montserrat',
      url: staticFile('fonts/Montserrat-Black.ttf'),
      weight: '900',
      style: 'italic',
    });
  } catch (e) {
    console.warn('[loadFonts] Failed to load local Montserrat-Black:', e);
  }

  try {
    loadGoogleInter('normal', {
      weights: ['700', '900'],
    });
  } catch (e) {
    console.warn('[loadFonts] Failed to load Google Inter:', e);
  }
};
