import { Spritesheet, Texture, SpritesheetData } from 'pixi.js';
import { ANIMATION_FRAMES } from './avatarPixelData';
import { PALETTES, ColorPalette } from './colorPalettes';
import { DESK_PIXELS, DESK_COLORS, CHAIR_PIXELS, CHAIR_COLORS } from './deskPixelData';
import {
  FLOOR_TILE_A, FLOOR_TILE_B, FLOOR_COLORS,
  WALL_TILE, WALL_COLORS,
  PLANT_PIXELS, PLANT_COLORS,
  WATER_COOLER_PIXELS, WATER_COOLER_COLORS,
} from './officePixelData';

const AVATAR_W = 16;
const AVATAR_H = 24;
const SHEET_W = 1024;
const SHEET_H = 1024;

// Palette index to color key mapping
const PALETTE_MAP: Record<number, keyof ColorPalette> = {
  1: 'skin',
  2: 'hair',
  3: 'shirt',
  4: 'pants',
  5: 'shoes',
  6: 'outline',
  7: 'highlight',
};

function drawPixelGrid(
  ctx: CanvasRenderingContext2D,
  pixels: number[][],
  colors: Record<number, string>,
  startX: number,
  startY: number
) {
  for (let row = 0; row < pixels.length; row++) {
    for (let col = 0; col < pixels[row].length; col++) {
      const val = pixels[row][col];
      if (val === 0) continue;
      const color = colors[val];
      if (!color) continue;
      ctx.fillStyle = color;
      ctx.fillRect(startX + col, startY + row, 1, 1);
    }
  }
}

function drawAvatarFrame(
  ctx: CanvasRenderingContext2D,
  frame: number[][],
  palette: ColorPalette,
  startX: number,
  startY: number
) {
  const colorMap: Record<number, string> = {};
  for (const [idx, key] of Object.entries(PALETTE_MAP)) {
    colorMap[Number(idx)] = palette[key];
  }
  drawPixelGrid(ctx, frame, colorMap, startX, startY);
}

let cachedSpriteSheet: Spritesheet | null = null;

export async function generateTradingFloorSpriteSheet(): Promise<Spritesheet> {
  if (cachedSpriteSheet) return cachedSpriteSheet;

  const canvas = document.createElement('canvas');
  canvas.width = SHEET_W;
  canvas.height = SHEET_H;
  const ctx = canvas.getContext('2d')!;
  ctx.imageSmoothingEnabled = false;

  const frames: Record<string, { frame: { x: number; y: number; w: number; h: number } }> = {};
  const animations: Record<string, string[]> = {};

  let currentY = 0;

  // === Draw avatar frames for each palette ===
  const paletteKeys = Object.keys(PALETTES);
  const animationNames = Object.keys(ANIMATION_FRAMES);

  for (let pi = 0; pi < paletteKeys.length; pi++) {
    const paletteKey = paletteKeys[pi];
    const palette = PALETTES[paletteKey];

    for (let ai = 0; ai < animationNames.length; ai++) {
      const animName = animationNames[ai];
      const animFrames = ANIMATION_FRAMES[animName];
      const animFrameNames: string[] = [];

      for (let fi = 0; fi < animFrames.length; fi++) {
        const frameName = `${paletteKey}_${animName}_${fi}`;
        const x = (ai * animFrames.length + fi) * AVATAR_W;
        const y = pi * AVATAR_H;

        // Wrap to next row if exceeding sheet width
        const actualX = (x % SHEET_W);
        const actualY = y + Math.floor(x / SHEET_W) * AVATAR_H;

        drawAvatarFrame(ctx, animFrames[fi], palette, actualX, actualY);
        frames[frameName] = {
          frame: { x: actualX, y: actualY, w: AVATAR_W, h: AVATAR_H }
        };
        animFrameNames.push(frameName);
      }

      animations[`${paletteKey}_${animName}`] = animFrameNames;
    }
  }

  // === Draw desk sprite ===
  const deskY = paletteKeys.length * AVATAR_H + AVATAR_H; // leave gap
  drawPixelGrid(ctx, DESK_PIXELS, DESK_COLORS, 0, deskY);
  frames['desk'] = { frame: { x: 0, y: deskY, w: 32, h: 20 } };

  // === Draw chair sprite ===
  drawPixelGrid(ctx, CHAIR_PIXELS, CHAIR_COLORS, 34, deskY);
  frames['chair'] = { frame: { x: 34, y: deskY, w: 12, h: 8 } };

  // === Draw floor tiles ===
  const floorY = deskY + 22;
  drawPixelGrid(ctx, FLOOR_TILE_A, FLOOR_COLORS, 0, floorY);
  frames['floor_a'] = { frame: { x: 0, y: floorY, w: 16, h: 16 } };

  drawPixelGrid(ctx, FLOOR_TILE_B, FLOOR_COLORS, 18, floorY);
  frames['floor_b'] = { frame: { x: 18, y: floorY, w: 16, h: 16 } };

  // === Draw wall tile ===
  drawPixelGrid(ctx, WALL_TILE, WALL_COLORS, 36, floorY);
  frames['wall'] = { frame: { x: 36, y: floorY, w: 16, h: 16 } };

  // === Draw decorations ===
  const decoY = floorY + 18;
  drawPixelGrid(ctx, PLANT_PIXELS, PLANT_COLORS, 0, decoY);
  frames['plant'] = { frame: { x: 0, y: decoY, w: 8, h: 12 } };

  drawPixelGrid(ctx, WATER_COOLER_PIXELS, WATER_COOLER_COLORS, 10, decoY);
  frames['water_cooler'] = { frame: { x: 10, y: decoY, w: 8, h: 14 } };

  // === Create PixiJS Spritesheet ===
  const texture = Texture.from({
    resource: canvas,
    scaleMode: 'nearest',
  });

  const data: SpritesheetData = {
    frames,
    meta: { scale: 1 },
    animations,
  };

  const sheet = new Spritesheet(texture, data);
  await sheet.parse();

  cachedSpriteSheet = sheet;
  return sheet;
}
