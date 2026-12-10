// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {AaveV3BalancerFlashLiquidator} from "../src/AaveV3BalancerFlashLiquidator.sol";
import {MorphoBlueFlashLiquidator} from "../src/MorphoBlueFlashLiquidator.sol";

interface Vm {
    function envAddress(string calldata name) external returns (address);
    function startBroadcast() external;
    function stopBroadcast() external;
}

contract DeployArbitrum {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    address constant BALANCER_VAULT = 0xBA12222222228d8Ba445958a75a0704d566BF2C8;
    address constant AAVE_POOL      = 0x794a61358D6845594F94dc1DB02A252b5b4814aD;
    address constant MORPHO         = 0x6c247b1F6182318877311737BaC0844bAa518F5e;
    address constant UNIV3_ROUTER   = 0xE592427A0AEce92De3Edee1F18E0157C05861564;

    address constant WBTC   = 0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f;
    address constant WETH   = 0x82aF49447D8a07e3bd95BD0d56f35241523fBab1;
    address constant WSTETH = 0x5979D7b546E38E414F7E9822514be443A4800529;
    address constant USDC   = 0xaf88d065e77c8cC2239327C5EDb3A432268e5831;
    address constant USDT   = 0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9;

    function run() external returns (AaveV3BalancerFlashLiquidator aaveLiq, MorphoBlueFlashLiquidator morphoLiq) {
        address profitVault = vm.envAddress("PROFIT_VAULT");
        address hotExecutor = vm.envAddress("HOT_EXECUTOR");

        address[] memory cols = new address[](3);
        cols[0] = WBTC;
        cols[1] = WETH;
        cols[2] = WSTETH;

        address[] memory debts = new address[](3);
        debts[0] = USDC;
        debts[1] = USDT;
        debts[2] = WETH;

        address[] memory morphoTokens = new address[](5);
        morphoTokens[0] = WBTC;
        morphoTokens[1] = WETH;
        morphoTokens[2] = WSTETH;
        morphoTokens[3] = USDC;
        morphoTokens[4] = USDT;

        vm.startBroadcast();
        aaveLiq = new AaveV3BalancerFlashLiquidator(
            BALANCER_VAULT, AAVE_POOL, UNIV3_ROUTER, profitVault, hotExecutor, cols, debts
        );
        morphoLiq = new MorphoBlueFlashLiquidator(
            MORPHO, UNIV3_ROUTER, profitVault, hotExecutor, morphoTokens
        );
        vm.stopBroadcast();
    }
}
