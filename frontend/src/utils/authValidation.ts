export interface PasswordStrengthCheck {
  minLength: boolean;
  hasUppercase: boolean;
  hasLowercase: boolean;
  hasDigit: boolean;
  hasSpecial: boolean;
  isValid: boolean;
}

const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
const SPECIAL_CHAR_REGEX = /[^A-Za-z0-9]/;

export const validateEmail = (email: string): string | null => {
  const trimmed = email.trim();
  if (!trimmed) {
    return 'Email address is required.';
  }
  if (!EMAIL_REGEX.test(trimmed)) {
    return 'Please enter a valid email address.';
  }
  return null;
};

export const validateFullName = (fullName: string): string | null => {
  const trimmed = fullName.trim();
  if (!trimmed) {
    return 'Full name is required.';
  }
  if (trimmed.length < 2) {
    return 'Full name must be at least 2 characters.';
  }
  if (trimmed.length > 150) {
    return 'Full name must be 150 characters or fewer.';
  }
  if (/[<>]/.test(trimmed)) {
    return 'Full name contains unsupported characters.';
  }
  return null;
};

export const evaluatePasswordStrength = (password: string): PasswordStrengthCheck => {
  const minLength = password.length >= 10;
  const hasUppercase = /[A-Z]/.test(password);
  const hasLowercase = /[a-z]/.test(password);
  const hasDigit = /\d/.test(password);
  const hasSpecial = SPECIAL_CHAR_REGEX.test(password);

  return {
    minLength,
    hasUppercase,
    hasLowercase,
    hasDigit,
    hasSpecial,
    isValid: minLength && hasUppercase && hasLowercase && hasDigit && hasSpecial,
  };
};

export const validatePassword = (password: string): string | null => {
  if (!password) {
    return 'Password is required.';
  }
  const strength = evaluatePasswordStrength(password);
  if (!strength.minLength) {
    return 'Password must be at least 10 characters long.';
  }
  if (!strength.hasUppercase) {
    return 'Password must contain at least one uppercase letter.';
  }
  if (!strength.hasLowercase) {
    return 'Password must contain at least one lowercase letter.';
  }
  if (!strength.hasDigit) {
    return 'Password must contain at least one number.';
  }
  if (!strength.hasSpecial) {
    return 'Password must contain at least one special character.';
  }
  return null;
};

export const validateConfirmPassword = (password: string, confirmPassword: string): string | null => {
  if (!confirmPassword) {
    return 'Please confirm your password.';
  }
  if (password !== confirmPassword) {
    return 'Passwords do not match.';
  }
  return null;
};
