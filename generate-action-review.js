#!/usr/bin/env node
/**
 * Action Item Review Dashboard Generator
 *
 * Reads JSON from data/ and template.html, injects ACTION_REVIEW_DATA,
 * writes self-contained HTML to output/{company-slug}/{date}/Action_Review_{date}.html.
 *
 * Usage:
 *   node action-review/generate-action-review.js                                                  # all JSONs in data/
 *   node action-review/generate-action-review.js data/hoa-living_action-review_2026-03-16.json     # single file
 */

const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

const ROOT = __dirname;
const DATA_DIR = path.join(ROOT, 'data');
const TEMPLATE_PATH = path.join(ROOT, 'template.html');
// template-simple.html replaced by customer-facing Excel (Commitment_Review_*.xlsx)
const OUTPUT_ROOT = path.join(
  process.env.HOME || process.env.USERPROFILE,
  'OneDrive - Vantaca, LLC', 'HOAi - Documents', 'Voice', 'Ad Hoc Analyses'
);

// Map slugs to existing OneDrive folder names
const FOLDER_MAP = {
  'hoa-living': 'HOALiving',
  'hoaliving': 'HOALiving',
  'ace-property-management': 'ACE PM',
  'cmgt': 'CMGT',
  'kentuckiana': 'Kentuckiana',
};

function companyFolder(slug) {
  return FOLDER_MAP[slug] || slug;
}

function isDataFile(filename) {
  return filename.endsWith('.json') && filename.includes('action-review');
}

function injectData(templatePath, data) {
  let html = fs.readFileSync(templatePath, 'utf8');
  const dataJson = JSON.stringify(data, null, 2).replace(/<\/script>/gi, '<\\/script>');
  html = html.replace(
    'const ACTION_REVIEW_DATA = {};',
    `const ACTION_REVIEW_DATA = ${dataJson};`
  );
  return html;
}

function generate(jsonPath, customerOnly = false) {
  const filename = path.basename(jsonPath);
  console.log(`  Processing: ${filename}`);

  // Read and parse JSON
  const data = JSON.parse(fs.readFileSync(jsonPath, 'utf8'));
  const slug = data.company_slug || 'unknown';
  const reviewDate = data.review_date || 'unknown';

  const outputDir = path.join(OUTPUT_ROOT, companyFolder(slug), 'Action Item Review', reviewDate);
  if (!fs.existsSync(outputDir)) {
    fs.mkdirSync(outputDir, { recursive: true });
  }

  let outputPath;
  const xlsxScript = path.join(ROOT, 'generate-action-review-xlsx.py');

  // --- Detailed (internal) report ---
  if (!customerOnly) {
    if (!fs.existsSync(TEMPLATE_PATH)) {
      console.error(`ERROR: ${TEMPLATE_PATH} not found.`);
      process.exit(1);
    }
    const html = injectData(TEMPLATE_PATH, data);
    outputPath = path.join(outputDir, `Action_Review_${reviewDate}.html`);
    fs.writeFileSync(outputPath, html, 'utf8');

    const sizeMb = (Buffer.byteLength(html) / (1024 * 1024)).toFixed(2);
    const totalCalls = data.summary?.total_calls || 0;
    const brokenPromises = data.summary?.broken_promises || 0;
    const fulfillment = data.summary?.promise_fulfillment_rate ?? 100;
    console.log(`    -> ${outputPath} (${sizeMb} MB, ${totalCalls} calls, ${brokenPromises} broken promises, ${fulfillment}% fulfillment)`);

    // Generate internal Excel workbook alongside HTML
    try {
      execSync(`python "${xlsxScript}" "${jsonPath}"`, { stdio: 'inherit' });
    } catch (e) {
      console.warn(`    WARN: Excel generation failed: ${e.message}`);
    }
  }

  // --- Customer-facing Excel (replaces template-simple.html) ---
  try {
    execSync(`python "${xlsxScript}" --customer "${jsonPath}"`, { stdio: 'inherit' });
  } catch (e) {
    console.warn(`    WARN: Customer Excel generation failed: ${e.message}`);
  }

  return outputPath;
}

function main() {
  console.log('[generate-action-review] Starting...');

  const args = process.argv.slice(2);
  let jsonFiles = [];

  if (args.length === 0 || args.includes('--all')) {
    // Process all JSON files in data/
    if (!fs.existsSync(DATA_DIR)) {
      console.error(`ERROR: ${DATA_DIR} not found. Run fetch-action-review.py first.`);
      process.exit(1);
    }
    jsonFiles = fs.readdirSync(DATA_DIR)
      .filter(isDataFile)
      .map(f => path.join(DATA_DIR, f));
  } else {
    // Process specific files
    for (const arg of args) {
      if (arg.startsWith('--')) continue;
      const resolved = path.isAbsolute(arg) ? arg : path.resolve(arg);
      if (fs.existsSync(resolved)) {
        jsonFiles.push(resolved);
      } else {
        // Try relative to data dir
        const inData = path.join(DATA_DIR, arg);
        if (fs.existsSync(inData)) {
          jsonFiles.push(inData);
        } else {
          console.warn(`  WARN: File not found: ${arg}`);
        }
      }
    }
  }

  if (jsonFiles.length === 0) {
    console.error('No JSON files found to process.');
    process.exit(1);
  }

  const customerOnly = args.includes('--simple') || args.includes('--customer');

  console.log(`  Found ${jsonFiles.length} JSON file(s)${customerOnly ? ' (customer-only mode)' : ''}`);
  const outputs = jsonFiles.map(f => generate(f, customerOnly));

  console.log(`\n[generate-action-review] Generated ${outputs.length} review(s). Done.`);
}

main();
