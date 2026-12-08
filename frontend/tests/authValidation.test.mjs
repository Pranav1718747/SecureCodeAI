import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import esbuild from 'esbuild';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const frontendRoot = path.resolve(__dirname, '..');

const loadTsModule = async (relPath) => {
  const fullPath = path.join(frontendRoot, relPath);
  const result = await esbuild.build({
    entryPoints: [fullPath],
    bundle: false,
    write: false,
    format: 'esm',
    platform: 'neutral',
  });
  const code = result.outputFiles[0].text;
  const encoded = Buffer.from(code, 'utf8').toString('base64');
  return import(`data:text/javascript;base64,${encoded}`);
};

const validation = await loadTsModule('src/utils/authValidation.ts');

test('validateEmail enforces non-empty valid email format', () => {
  assert.ok(validation.validateEmail('') !== null);
  assert.ok(validation.validateEmail('not-valid') !== null);
  assert.ok(validation.validateEmail('bad@domain') !== null);
  assert.equal(validation.validateEmail('analyst@securecode-ai.com'), null);
});

test('validateFullName rejects empty, too short, and unsafe tag input', () => {
  assert.ok(validation.validateFullName('') !== null);
  assert.ok(validation.validateFullName('A') !== null);
  assert.ok(validation.validateFullName('<script>xss</script>') !== null);
  assert.equal(validation.validateFullName('Alex Morgan'), null);
});

test('validatePassword enforces enterprise complexity rules', () => {
  assert.ok(validation.validatePassword('') !== null);
  assert.ok(validation.validatePassword('Short1!') !== null);
  assert.ok(validation.validatePassword('nouppercase1!') !== null);
  assert.ok(validation.validatePassword('NOLOWERCASE1!') !== null);
  assert.ok(validation.validatePassword('NoDigitsHere!') !== null);
  assert.ok(validation.validatePassword('NoSpecialChar123') !== null);
  assert.equal(validation.validatePassword('Str0ng!Password#2026'), null);

  const strength = validation.evaluatePasswordStrength('Str0ng!Password#2026');
  assert.deepEqual(strength, {
    minLength: true,
    hasUppercase: true,
    hasLowercase: true,
    hasDigit: true,
    hasSpecial: true,
    isValid: true,
  });
});

test('validateConfirmPassword checks match equality', () => {
  assert.ok(validation.validateConfirmPassword('Str0ng!Password#2026', '') !== null);
  assert.ok(validation.validateConfirmPassword('Str0ng!Password#2026', 'Mismatch!123') !== null);
  assert.equal(
    validation.validateConfirmPassword('Str0ng!Password#2026', 'Str0ng!Password#2026'),
    null
  );
});

test('frontend auth files never write tokens or passwords to localStorage', () => {
  const filesToCheck = [
    'src/services/api.ts',
    'src/services/authService.ts',
    'src/store/authSlice.ts',
    'src/pages/Login.tsx',
    'src/pages/Register.tsx',
    'src/pages/ForgotPassword.tsx',
    'src/pages/ResetPassword.tsx',
    'src/pages/VerifyEmail.tsx',
  ];

  for (const rel of filesToCheck) {
    const content = fs.readFileSync(path.join(frontendRoot, rel), 'utf8');
    assert.equal(
      content.includes('localStorage.setItem'),
      false,
      `${rel} must not write auth data to localStorage`
    );
  }
});
