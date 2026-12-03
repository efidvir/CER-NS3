#!/usr/bin/env python3
"""
SFL based algorithm for testing the validation framework
This simulates what your actual algorithm would do
"""

import json
import argparse
import sys
from pathlib import Path

from datetime import datetime
from operator import indexOf

from alg_sfl_based.sfl_based_fuzzy_error_functions import fuzzy_errors
from alg_sfl_based.sfl_based_helpers import normalize_diagnoses, prettyprint_spectrum
from alg_sfl_based.sfl_based_staccato import staccato
from alg_sfl_based.sfl_based_fuzzy_ranking_function import fuzzy_ranking_function


def open_json_file(input_file):
    # ### try loading an input file
    try:
        with open(input_file, 'r') as f:
            data = json.load(f)
            return data
    except FileNotFoundError:
        print(f"Error: {input_file} not found", file=sys.stderr)
        return None
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON in {input_file}: {e}", file=sys.stderr)
        return None


def sfl_based(input_file):
    """Analyze the algorithm input and return a result"""

    # ### Open input file
    input_data = open_json_file(input_file)

    # ### Open modelled symptoms file
    MST = open_json_file(f"alg_sfl_based/modelled_symptoms.json")
    
    # Extract COMPS, SD, OBS
    COMPS = input_data.get('COMPS', [])
    SD = input_data.get('SD', [])
    OBS = input_data.get('OBS', [])

    # ### extract components
    components = []
    for vpn in SD["vpns"].values():
        for c in vpn["devices"]:
            if c not in components:
                components.append(c)
    components = list(set(components))

    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: Creating activity matrix and error vector...")

    # ### create activity matrix
    activity_matrix = [[0 for _ in range(len(components))] for _ in range(len(components))]
    for vpn in SD["vpns"].values():
        for i, c1 in enumerate(vpn["devices"]):
            for j, c2 in enumerate(vpn["devices"][i:]):
                activity_matrix[indexOf(components, c2)][indexOf(components, c1)] = 1

    # ### create fuzzy error vector
    error_vector = [0 for _ in range(len(components))]
    components_fuzzy_errors = {}
    for c in components:
        components_fuzzy_errors[str(c)] = []
    mst = list(map(lambda x: x["type"], MST["modelled_symptoms"]))
    for io, o in enumerate(OBS):
        for s in o["symptoms"]:
            if s["type"] in mst:
                ms = list(filter(lambda x: x["type"] == s["type"], MST["modelled_symptoms"]))[0]
                e_fuzzy = fuzzy_errors[s["type"]](s, ms)
                components_fuzzy_errors[str(s["location"])].append(e_fuzzy)
    for ic, c in enumerate(components_fuzzy_errors):
        if len(components_fuzzy_errors[c]) > 0:
            error_vector[ic] = sum(components_fuzzy_errors[c]) / len(components_fuzzy_errors[c])

    # ### DEBUG: print activity matrix and error vector:
    print(f"Activity matrix and error vector:")
    for r in range(len(activity_matrix)):
        if components[r] < 100:
            print(f"{components[r]}\t", end="")
        else:
            print(f"{components[r]} ", end="")
        for c in range(len(activity_matrix[r])):
            print(f" {activity_matrix[r][c]}", end="")
        print(f"\t  {error_vector[r]}")
    prettyprint_spectrum(activity_matrix, error_vector, components)

    # ### calculate conflicts
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")} Calculate conflicts...")
    conflicts = [[j for j in range(len(activity_matrix[i])) if activity_matrix[i][j] == 1] for i in
                 range(len(activity_matrix)) if error_vector[i] == 1]

    # ### DEBUG: print conflicts
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")} Conflicts:")
    conflicts_verbose = [[components[j] for j in conflict] for conflict in conflicts]
    print(f"[")
    for cv in conflicts_verbose:
        print(f"\t {cv}")
    print(f"]")

    # ### use stacatto to generate diagnoses
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: Generate diagnoses...")
    diagnoses = [list(fs) for fs in staccato(conflicts)]

    # ### order diagnoses by cardinality
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: Order diagnoses by cardinality...")
    for l in diagnoses:
        l.sort()
    diagnoses = sorted(diagnoses, key=lambda x: (len(x), x))

    # ### DEBUG: print diagnoses (unranked)
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: Diagnoses (unranked):")
    diagnoses_verbose = [[components[j] for j in diagnosis] for diagnosis in diagnoses]
    print(f"[")
    for dv in diagnoses_verbose:
        print(f"\t {dv}")
    print(f"]")

    # ### fuzzy rank the diagnoses
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: Fuzzy rank diagnoses...")
    spectrum = []
    for i, row in enumerate(activity_matrix):
        r = []
        for col in row:
            r.append(col)
        r.append(error_vector[i])
        spectrum.append(r)
    fuzzy_ranked_diagnoses = fuzzy_ranking_function(spectrum, diagnoses, 0.5)

    # ### add interaction coefficient information
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: calculate discount factors...")
    """
    - df(c) is a discount factor given to component c and is calculated as such:
      df(c) = sum_{v in CV_c}( 1/|CV_c| * [sum_{s in SYMC}( dist(c,s,v) )] )
      where:
        - CV_c are the vpns that go through component c
        - SYMC is the set of components raising symptoms
        - dist(c, s, v) is the distance from c to s in SYMC that goes through v in CV_c
    """
    df = {}
    CV = {}
    for c in components:
        c_vpns = []
        for v in SD["vpns"].keys():
            if c in SD["vpns"][v]["devices"]:
                c_vpns.append(v)
        CV[str(c)] = c_vpns
    SYMC = []
    for o in OBS:
        for s in o["symptoms"]:
            if s["type"] in mst:
                if s["location"] not in SYMC:
                    SYMC.append(s["location"])
    for c in components:
        df_c = 0.0
        for v in CV[str(c)]:
            denominator = 1.0 / len(CV[str(c)])
            sum_dist = 0.0
            for s in SYMC:
                if s in SD["vpns"][v]["devices"]:
                    si = indexOf(SD["vpns"][v]["devices"], s)
                    ci = indexOf(SD["vpns"][v]["devices"], c)
                    dcs = si - ci
                    sum_dist = sum_dist + dcs
            df_c = df_c + denominator * sum_dist
        df[c] = df_c
    dfn = {}
    epsilon = 1e-5
    min_val = min(df.values())
    max_val = max(df.values())
    range_val = max_val - min_val + epsilon
    for c in df.keys():
        dfn[c] = (df[c] - min_val + epsilon) / range_val

    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: add interaction coefficient...")
    """
    - for a diagnosis d, the ranked diagnosis is: r(d) = f(d) * ic(d)
      where:
        - f(d) is the fuzzy ranking of that diagnosis, as it appears in the paper:
          "A Framework for Automatic Debugging of Functional and Degradation Failures"
          instead of eq. 4, we use eq. 10 (in file algs_helpers_fuzzy_ranking_est_func_min lines 11-20)
        - ic(d) is the interaction coefficient for that diagnosis and is calculated as such:
          ic(d) = mul_{c in d} df(c)
    """
    ranked_diagnoses_with_coefficient = []
    for d in fuzzy_ranked_diagnoses:
        ic_d = 1.0
        for i in d[0]:
            ic_d = ic_d * dfn[components[i]]
        ranked_diagnoses_with_coefficient.append([d[0], ic_d, d[2]])

    # ### normalize the diagnoses
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: normalize diagnoses...")
    ranked_diagnoses_normalized = normalize_diagnoses(ranked_diagnoses_with_coefficient)

    # ### transform the diagnoses to verbal
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: transform to verbal...")
    ranked_diagnoses_verbal = []
    for d in ranked_diagnoses_normalized:
        vd = []
        for ci in d[0]:
            vd.append(components[ci])
        ranked_diagnoses_verbal.append((vd, d[1]))

    # ### sort the diagnoses according to their rank descending
    print(f"{datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}: sort diagnoses by rank descending...")
    fuzzy_ranked_diagnoses.sort(key=lambda di: (-di[1], len(di[0])))
    ranked_diagnoses_normalized.sort(key=lambda di: (-di[1], len(di[0])))
    ranked_diagnoses_verbal.sort(key=lambda di: (-di[1], len(di[0])))

    return {
        "root_cause": "unknown",
        "location": ranked_diagnoses_verbal[0][0],
        "confidence": ranked_diagnoses_verbal[0][1],
        "evidence": [],
        "timestamp": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
        "analysis_notes": f"SFL based analysis"
    }

def main():
    parser = argparse.ArgumentParser(description='SFL based algorithm')
    parser.add_argument('--input', required=True, help='Path to algorithm_input.json')
    parser.add_argument('--output', default='algorithm_output.json', help='Output file path')
    
    args = parser.parse_args()
    
    # Analyze the input
    result = sfl_based(args.input)
    
    if result is None:
        sys.exit(1)
    
    # Write the result
    try:
        with open(args.output, 'w') as f:
            json.dump(result, f, indent=2)
        print(f"SFL based algorithm result written to {args.output}")
        print(f"Root cause: {result['root_cause']}")
        print(f"Location: {result['location']}")
        print(f"Confidence: {result['confidence']}")
        print(f"Evidence: {result['evidence']}")
        print(f"Timestamp: {result['timestamp']}")
        print(f"Analysis notes: {result['analysis_notes']}")
    except Exception as e:
        print(f"Error writing output: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main() 