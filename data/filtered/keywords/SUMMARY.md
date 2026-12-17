# NIH Biomarker Funding Analysis - Summary

Generated: 2026-04-03 15:41:15

## Per-Year Results

| Year | Biomarker Relevant Spending | Explicit Biomarker Spending | Matched Projects | Total Scanned |
|------|------------------------------|------------------------------|------------------|---------------|
| 2004 | $1.71B | $0.50B | 6,524 | 65,000 |
| 2005 | $0.11B | $0.07B | 337 | 50,000 |
| 2006 | $0.09B | $0.08B | 349 | 55,000 |
| 2007 | $2.76B | $0.30B | 7,633 | 65,000 |
| 2008 | $2.84B | $0.32B | 8,477 | 70,000 |
| 2009 | $4.86B | $1.74B | 12,737 | 80,000 |
| 2010 | $5.08B | $1.96B | 12,464 | 80,000 |
| 2011 | $4.96B | $1.98B | 12,164 | 80,000 |
| 2012 | $6.59B | $2.66B | 13,553 | 80,000 |
| 2013 | $2.31B | $0.37B | 4,240 | 80,000 |
| 2014 | $5.88B | $0.57B | 11,586 | 80,000 |
| 2015 | $6.24B | $0.69B | 12,357 | 80,000 |
| 2016 | $7.68B | $2.10B | 15,049 | 80,000 |
| 2017 | $8.84B | $2.63B | 16,655 | 73,144 |
| 2018 | $4.10B | $1.30B | 8,510 | 80,826 |
| 2019 | $10.59B | $3.42B | 19,870 | 79,469 |
| 2020 | $12.00B | $3.80B | 20,865 | 82,428 |
| 2021 | $12.21B | $4.07B | 21,824 | 82,940 |
| 2022 | $13.27B | $4.39B | 22,867 | 83,891 |
| 2023 | $13.95B | $5.02B | 23,854 | 85,118 |
| 2024 | $14.36B | $5.14B | 24,246 | 83,501 |

### Column Definitions

- **Year**: NIH fiscal year
- **Biomarker Relevant Spending**: Total TOTAL_COST for all matched projects
- **Explicit Biomarker Spending**: Total TOTAL_COST for projects matching core biomarker terms
- **Matched Projects**: Projects where PROJECT_TITLE or PROJECT_TERMS fields contain any biomarker search term (case-insensitive, with AND logic for terms containing '+')
- **Total Scanned**: Total projects examined in NIH ExPORTER RePORTER_PRJ_C_FY{year}.csv file

### Search Terms Used

**Core biomarker terms (4):**
- biomarker, clinical marker, surrogate endpoint, imaging marker

**Expanded biomarker terms (10):**
- biomarker, clinical marker, surrogate endpoint, imaging marker, digital biomarker, intermediate outcome, endophenotype, genetic marker, clinical+omics, clinical+imaging

## Overall Statistics

### Projects
- **Total Matched Projects (Expanded)**: 276,161
- **Explicit Biomarker Projects (Core)**: 89,897
- **Other Biomarker-Related Projects**: 186,264
- **Total Scanned Projects**: 1,596,317
- **Overall Match Rate**: 17.3%
- **Explicit Biomarker Rate**: 5.6%

### Funding
- **Biomarker Relevant Spending**: $140.44B
- **Explicit Biomarker Spending**: $43.13B (30.7%)

### Processing
- **Years Available**: 21
- **Year Range**: 2004-2024

## Output Files

Individual year files saved to `data/filtered/`:
- `biomarker_FY2004.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2005.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2006.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2007.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2008.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2009.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2010.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2011.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2012.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2013.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2014.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2015.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2016.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2017.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2018.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2019.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2020.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2021.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2022.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2023.csv` (includes `EXPLICIT_BIOMARKER` column)
- `biomarker_FY2024.csv` (includes `EXPLICIT_BIOMARKER` column)

## Data Structure

- **Deduplication Key**: (APPLICATION_ID, FY)
- **Search Columns**: PROJECT_TITLE, PROJECT_TERMS
- **Search Logic**: OR across all terms, AND logic for terms with '+'
- **Case Sensitivity**: Case-insensitive matching
- **EXPLICIT_BIOMARKER Column**: TRUE for projects matching core terms (biomarker, clinical marker, surrogate endpoint, imaging marker)

## Data Quality Notes

**Known issues with NIH ExPORTER source data:**
- **FY2005**: PROJECT_TERMS field only 68% populated (vs 89% in FY2004)
- **FY2006**: PROJECT_TERMS field completely empty (0% populated)
- Impact: These years show artificially low match counts since matches rely heavily on PROJECT_TERMS keywords
- FY2004, FY2007-2024: PROJECT_TERMS field 86-89% populated (normal)

