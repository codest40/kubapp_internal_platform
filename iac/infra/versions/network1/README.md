# Network Infrastructure Update — Version 1

## Overview

This directory contains an extracted section of the KUBAPP infrastructure, presented to highlight the network implementation and the changes introduced during this iteration.

This version contains the initial implementation of the network infrastructure, including the first adjustments made to support an additional private subnet for Amazon RDS Proxy.

The primary objective was to introduce additional private IP address capacity within an existing Availability Zone without changing the existing network topology or unnecessarily creating additional NAT Gateways and private route tables.

The implementation also introduced independent subnet selections for Kubernetes workloads and RDS Proxy, while retaining the existing output structure consumed by downstream infrastructure modules.

## Network Design

The VPC spans two Availability Zones:

- Availability Zone A
- Availability Zone B

Initially, the infrastructure had one private subnet in each Availability Zone. Following an IP address exhaustion issue in subnet A, an additional private subnet was introduced in the same Availability Zone.

The resulting arrangement is:

| Private Subnet | CIDR | Availability Zone | Purpose |
|---|---|---|---|
| Subnet A | `10.0.11.0/24` | A | Kubernetes workloads |
| Subnet B | `10.0.12.0/24` | B | Kubernetes workloads |
| Subnet C | `10.0.13.0/24` | A | Additional capacity / RDS Proxy |

This provides three private subnets across two Availability Zones.

### Resource Distribution

Although there are three private subnets, NAT Gateways and private route tables remain provisioned once per Availability Zone.

| Resource | Quantity | Configuration |
|---|---:|---|
| Private subnets | 3 | One subnet per configured CIDR/AZ mapping |
| NAT Gateways | 2 | One per Availability Zone |
| Private route tables | 2 | One per Availability Zone |
| Private route table associations | 3 | One per private subnet |

Subnet A and subnet C share the private route table associated with Availability Zone A. Subnet B uses the route table associated with Availability Zone B.

This distinction allows multiple private subnets to exist within the same Availability Zone without introducing additional NAT Gateways or route tables.

## Terraform Configuration

The implementation separates subnet-level configuration from Availability Zone-level configuration.

### 1. Availability Zones

The unique Availability Zones are supplied independently:

```hcl
azs = [
  "us-east-1a",
  "us-east-1b"
]
```

This collection drives resources that should exist once per Availability Zone, particularly:

- NAT Gateways
- Private route tables

### 2. Private Subnet CIDRs

Private subnet CIDR blocks are supplied separately:

```hcl
private_subnets = [
  "10.0.11.0/24",
  "10.0.12.0/24",
  "10.0.13.0/24"
]
```

### 3. Private Subnet Availability Zone Mapping

Each subnet is mapped to its corresponding Availability Zone through a parallel list:

```hcl
private_subnet_azs = [
  "us-east-1a",
  "us-east-1b",
  "us-east-1a"
]
```

The ordering establishes the following relationship:

- Index 0: Subnet A → Availability Zone A
- Index 1: Subnet B → Availability Zone B
- Index 2: Subnet C → Availability Zone A

The private subnet resource uses `count` and `count.index` to associate each CIDR block with its corresponding Availability Zone.

### 4. Independent Subnet Selections

Different infrastructure consumers require different subnet selections.

Kubernetes workloads continue using the original two private subnets:

```hcl
workload_private_subnet_indices = [0, 1]
```

RDS Proxy uses subnet B and the newly introduced subnet C:

```hcl
rds_proxy_private_subnet_indices = local.db_mode_enabled ? [2, 1] : []
```

These selections are used when constructing the corresponding subnet ID outputs.

This keeps the additional subnet outside the existing workload subnet selection while making it available to the independently managed database connectivity infrastructure.

## Resource Creation and Associations

### Private Subnets

Private subnets are created using `count`, with the subnet CIDR and Availability Zone retrieved from their corresponding list positions.

### NAT Gateways and Private Route Tables

NAT Gateways and private route tables use `for_each` against the unique Availability Zone collection.

Consequently, their creation is driven by the number of Availability Zones rather than the number of private subnets.

### Private Route Table Associations

Each private subnet is associated with the route table corresponding to its configured Availability Zone.

The subnet-to-AZ mapping determines the association:

- Subnet A → Route table A
- Subnet B → Route table B
- Subnet C → Route table A

This allows multiple private subnets to share the same Availability Zone-level routing infrastructure.

## Downstream Infrastructure

The network module exposes subnet IDs through outputs used by other infrastructure modules.

### Kubernetes Workloads

The EKS module receives the workload private subnet IDs, preserving its existing subnet selection.

### EFS

EFS receives only the workload private subnet IDs rather than every private subnet.

This is important because EFS supports only one mount target per Availability Zone for a given file system. Passing all three private subnet IDs would attempt to create multiple mount targets in Availability Zone A.

Subnet C is therefore excluded from the EFS subnet selection.

### RDS Proxy

RDS Proxy receives its independently selected subnet IDs, corresponding to subnet B and subnet C.

This provides subnet access across both Availability Zones while allowing the proxy to use the additional IP address capacity introduced in subnet C.

## Design Considerations and Limitations

The implementation successfully separates resources that should exist per subnet from those that should exist per Availability Zone.

However, private subnet creation still relies on positional identity through `count`.

The relationship between the subnet CIDR list, Availability Zone mapping, and subnet selection lists depends on their ordering remaining consistent.

For example, rearranging the CIDR blocks or their corresponding Availability Zone mappings could cause Terraform to associate existing resource instances with different configurations because the resource instances are identified by numerical indexes.

The same positional dependency also affects subnet selections and the outputs consumed by downstream modules.

Although the current implementation is operational, this introduces a potential maintenance problem as the infrastructure evolves.

## Next Iteration

The next version will revisit the private subnet configuration and replace the positional approach with a key-based structure using `for_each`.

The intended improvements include:

1. Introduce one unified private subnet configuration using stable subnet names as map keys.
2. Store each subnet's CIDR block and Availability Zone together in its configuration.
3. Derive the unique Availability Zone collection from the unified subnet configuration.
4. Continue creating NAT Gateways and private route tables once per Availability Zone.
5. Replace positional subnet selections with stable subnet keys.
6. Update the network module outputs and downstream consumers to use the new structure.

The objective is to preserve the existing network design and resource relationships while removing the dependency on list ordering.

The current implementation remains the reference baseline for this next iteration.

---

**Version:** 1  
**Status:** Operational  
**Subnet creation:** `count`  
**NAT Gateway creation:** `for_each`  
**Private route table creation:** `for_each`  
**Subnet identity:** Positional indexes
