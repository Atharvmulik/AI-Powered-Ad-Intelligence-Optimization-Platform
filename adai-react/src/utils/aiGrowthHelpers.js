// src/utils/aiGrowthHelpers.js
// Pure helpers for the AI Growth card: verdict labels and the plain-English "what to do" lines.

const isNumber = (value) => typeof value === 'number' && Number.isFinite(value)

/** AUC verdict. 0.5 means the model ranks events no better than chance. */
export function aucVerdict(auc) {
  if (!isNumber(auc)) return { label: 'n/a', tone: 'neutral' }
  if (auc < 0.5) return { label: 'Worse than chance', tone: 'bad' }
  if (auc < 0.55) return { label: 'Poor', tone: 'bad' }
  if (auc < 0.7) return { label: 'Fair', tone: 'warn' }
  return { label: 'Good', tone: 'good' }
}

/** Predicted vs actual click rate (both fractions 0-1). */
export function calibrationVerdict(predicted, actual) {
  if (!isNumber(predicted) || !isNumber(actual)) return { label: 'n/a', tone: 'neutral' }
  const gap = (predicted - actual) * 100
  if (Math.abs(gap) < 3) return { label: 'Well calibrated', tone: 'good' }
  return { label: gap > 0 ? 'Over-predicts' : 'Under-predicts', tone: 'warn' }
}

/** Share of scored traffic flagged as fraud (percentage). */
export function fraudVerdict(flaggedRate) {
  if (!isNumber(flaggedRate)) return { label: 'n/a', tone: 'neutral' }
  return flaggedRate >= 10 ? { label: 'High', tone: 'warn' } : { label: 'Normal', tone: 'good' }
}

export const CONFIDENCE_TONE = { Low: 'warn', Medium: 'info', High: 'good' }

/** One sentence about tomorrow; a number is only shown when confidence is Medium or High. */
export function forecastSentence({ confidence, projected, growth, rSquared, days }) {
  if (isNumber(days) && days < 3) {
    return `Not enough history to forecast yet: ${days} day${days === 1 ? '' : 's'} of data in the last 7 (needs at least 3).`
  }
  const trusted = (confidence === 'Medium' || confidence === 'High') && isNumber(projected)
  if (!trusted) {
    const explained = isNumber(rSquared) ? ` (the trend explains ${Math.round(rSquared)}% of the day-to-day changes)` : ''
    return `Not enough pattern to forecast. Daily CTR moves too unevenly to project${explained}.`
  }
  const sign = growth >= 0 ? '+' : ''
  return `Expected about ${projected.toFixed(1)}% tomorrow (${sign}${Number(growth).toFixed(1)}% vs the 7-day average).`
}

/**
 * Up to two plain-English actions, most important first.
 * predicted / actual are fractions (0-1); flaggedRate and growth are percentages.
 */
export function recommendActions({ auc, predicted, actual, flaggedRate, confidence, growth }) {
  const actions = []
  if (isNumber(auc) && auc < 0.55) {
    actions.push("The model can't yet tell clickers from non-clickers, so don't use its scores for budgeting. Retrain it on your own data.")
  }
  if (isNumber(predicted) && isNumber(actual) && Math.abs(predicted - actual) * 100 >= 3) {
    const points = (Math.abs(predicted - actual) * 100).toFixed(1)
    actions.push(
      predicted > actual
        ? `Predictions run ${points} points above real clicks. Expect less than the model promises.`
        : `Predictions run ${points} points below real clicks. The model is too cautious.`,
    )
  }
  if (isNumber(flaggedRate) && flaggedRate >= 10) {
    actions.push(`${flaggedRate.toFixed(1)}% of traffic is flagged as fraud. Review the fraud log before scaling spend.`)
  }
  if ((confidence === 'Medium' || confidence === 'High') && isNumber(growth)) {
    if (growth <= -10) actions.push('CTR is trending down. Review recent creatives and targeting.')
    else if (growth >= 10) actions.push('CTR is trending up. Consider scaling the budget.')
  }
  if (actions.length === 0) actions.push('The model and traffic look healthy. No action needed.')
  return actions.slice(0, 2)
}